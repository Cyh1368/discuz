"""Loopback-only browser interface for one room run."""

from collections import deque
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

from .room import Room
from .tools import TOOLS


def serve(config, directory, transcript, port):
    events = []
    events_lock = Lock()
    stopping = Event()
    worker = None
    started = False
    dm_workers = {}
    shutdown = Event()

    def publish(event):
        with events_lock:
            events.append(event)

    room = Room(config, directory, transcript, publish, stopping)
    room.initialize()
    html = Path(__file__).with_name("room.html").read_bytes()
    stylesheet = (Path(__file__).with_name("static") / "webtui.css").read_bytes()
    agents = {agent.id: agent for agent in config.agents}
    private = {
        agent_id: Room(config, directory, transcript, publish, shutdown,
                       thread=agent_id, lock=room.lock)
        for agent_id in agents
    }

    pending_dm = {agent_id: deque() for agent_id in agents}

    def run_dm(agent_id):
        thread = private[agent_id]
        while not shutdown.is_set():
            with room.lock:
                if not pending_dm[agent_id]:
                    del dm_workers[agent_id]
                    thread.record("idle")
                    return
                number, text, publish_reply = pending_dm[agent_id].popleft()
                agent = agents[agent_id]
                if publish_reply:
                    messages = [
                        {"role": "system", "content": (
                            f"You are {agent.label}. {agent.instructions} "
                            "Write a standalone message for the public chat room. "
                            "Your entire reply will be posted verbatim. Use only the "
                            "public discussion and this explicit posting instruction."
                        )},
                        {"role": "user", "content": json.dumps({
                            "public_discussion": room.visible_history(agent_id),
                            "posting_instruction": text,
                        }, ensure_ascii=False)},
                    ]
                else:
                    messages = thread.prompt(agent, through=number)
            try:
                thread.speak(agent, number, messages=messages,
                             public_post=publish_and_discuss if publish_reply else None)
            except Exception as error:
                thread.record("error", error=str(error))

    def start_worker(message_limit=None):
        nonlocal worker
        room.closed = False
        room.finish_reason = None
        worker = Thread(target=run, args=(message_limit,), name="chatroom")
        room.record("running", follow_up=message_limit is not None)
        worker.start()

    def publish_and_discuss(speaker, text, *, published):
        with room.lock:
            room.publish_reply(speaker, text, published=published)
            if started and worker is None and not shutdown.is_set() and not stopping.is_set():
                start_worker(message_limit=len(agents))

    def run(message_limit):
        nonlocal worker
        while True:
            try:
                reason = room.run(message_limit=message_limit)
            except Exception as error:
                with room.lock:
                    room.closed = True
                    room.record("error", error=str(error))
                    worker = None
                return
            with room.lock:
                if (not stopping.is_set() and not shutdown.is_set()
                        and room.publication_revision > room.discussed_publication_revision):
                    room.closed = False
                    room.finish_reason = None
                    room.record("running", follow_up=True)
                    message_limit = len(agents)
                    continue
                room.closed = True
                room.record("stop", reason=reason)
                worker = None
                return

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send(self, status, body, kind="application/json"):
            if kind == "application/json":
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def trusted_host(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.trusted_host():
                return self.send(403, {"error": "Open the loopback URL printed by the server."})
            url = urlsplit(self.path)
            if url.path == "/":
                return self.send(200, html, "text/html; charset=utf-8")
            if url.path == "/static/webtui.css":
                return self.send(200, stylesheet, "text/css; charset=utf-8")
            if url.path == "/room":
                return self.send(200, {
                    "agents": [
                        {**asdict(agent), "tools": list(agent.tools) if config.max_tool_rounds else []}
                        for agent in agents.values()
                    ],
                    "tool_descriptions": {name: description
                                          for name, (_, description, _) in TOOLS.items()},
                    "directory": str(directory),
                    "max_messages": config.max_messages,
                    "web_search_available": config.web_search_available,
                })
            if url.path == "/events":
                match = re.fullmatch(r"after=([0-9]{1,12})", url.query)
                offset = int(match[1]) if match else 0
                with events_lock:
                    batch = events[offset:offset + 1000]
                return self.send(200, {"events": batch, "next": offset + len(batch)})
            return self.send(404, {"error": "Unknown route."})

        def do_POST(self):
            nonlocal started
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if not self.trusted_host() or self.headers.get("Origin") != origin:
                return self.send(403, {"error": "Requests must come from this room."})
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 1 <= length <= 64 * 1024 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a JSON request of at most 64 KiB.")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object.")
                if self.path == "/message":
                    text, recipient = data.get("text"), data.get("recipient")
                    if not isinstance(text, str) or not text.strip():
                        raise ValueError("Enter a message.")
                    if recipient is not None and (not isinstance(recipient, str) or recipient not in agents):
                        raise ValueError("Choose a configured recipient.")
                    publish_reply = data.get("publish_reply", False)
                    if type(publish_reply) is not bool or (publish_reply and recipient is None):
                        raise ValueError("Choose an agent before requesting a public post.")
                    if recipient is None:
                        room.intervene(text.strip())
                    else:
                        with room.lock:
                            thread = private[recipient]
                            thread.intervene(text.strip(), publish_reply=publish_reply)
                            pending_dm[recipient].append(
                                (len(thread.history), text.strip(), publish_reply)
                            )
                            if recipient not in dm_workers:
                                dm_workers[recipient] = Thread(target=run_dm, args=(recipient,))
                                thread.record("running")
                                dm_workers[recipient].start()
                elif self.path == "/start":
                    with room.lock:
                        if started or shutdown.is_set():
                            raise ValueError("This room can be started once.")
                        started = True
                        start_worker()
                elif self.path == "/stop":
                    with room.lock:
                        if worker is None or room.closed:
                            raise ValueError("The room is not running.")
                        stopping.set()
                        room.record("stopping")
                else:
                    return self.send(404, {"error": "Unknown route."})
            except (ValueError, UnicodeError) as error:
                return self.send(400, {"error": str(error)})
            self.send(200, {"ok": True})

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Open http://127.0.0.1:{server.server_port} in your browser.", flush=True)
        print(f"Transcript: {directory / 'transcript.jsonl'}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            stopping.set()
        finally:
            shutdown.set()
            with room.lock:
                room.closed = True
                pending = list(dm_workers.values())
                public_worker = worker
            for dm_worker in pending:
                dm_worker.join()
            if public_worker is not None:
                public_worker.join()
            elif not started:
                room.record("stop", reason="Browser server shut down before the run started.")
    return 0
