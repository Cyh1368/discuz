"""Run a configurable, recorded Ollama chatroom."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from threading import RLock

from .config import Config
from .env import load_env
from .ollama import stream_chat
from .compatible import stream_compatible
from .tools import execute, schemas


def display(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


class Room:
    def __init__(self, config, directory, transcript, publish=None, stop_requested=None, *, thread="room", lock=None):
        self.config = config
        self.directory = directory
        self.transcript = transcript
        self.history = []
        self.finish_reason = None
        self.cli = publish is None
        self.publish = publish or (lambda entry: None)
        self.lock = lock or RLock()
        self.thread = thread
        self.last_seen = {}
        self.interventions = 0
        self.publication_revision = 0
        self.discussed_publication_revision = 0
        self.closed = False
        self.stop_requested = stop_requested

    def emit(self, event, **fields):
        self.publish({"event": event, "thread": self.thread, **fields})

    def record(self, event, **fields):
        entry = {
            "time": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "thread": self.thread,
            **fields,
        }
        with self.lock:
            self.transcript.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.transcript.flush()
            self.publish(entry)

    def post(self, speaker, text, event="message", **metadata):
        with self.lock:
            message = {"speaker": speaker, "text": text}
            if event == "message":
                message["number"] = len(self.history) + 1
                self.history.append(message)
            self.record(event, **message, **metadata)

    def intervene(self, text, **metadata):
        with self.lock:
            if self.closed or self.stopping():
                raise ValueError("This room is stopping or has ended.")
            self.post("human", text, **metadata)
            self.interventions += 1

    def publish_reply(self, speaker, text, *, published):
        with self.lock:
            self.post(speaker, text, published=published)
            self.publication_revision += 1
            self.interventions += 1

    def visible_history(self, agent_id):
        with self.lock:
            return list(self.history)

    def prompt(self, agent, *, through=None):
        history = self.visible_history(agent.id)
        if through is not None:
            # Later user messages are queued, but earlier completed replies stay visible.
            history = [message for message in history
                       if message["number"] <= through or message["speaker"] != "human"]
        size = self.config.history_messages
        if size and len(history) > size:
            cutoff = max(1, len(history) - size)
            seen = self.last_seen.get(agent.id, 0)
            history = [
                message for index, message in enumerate(history)
                if index == 0 or index >= cutoff or message["number"] > seen
            ]
        self.last_seen[agent.id] = history[-1]["number"]
        roster = ", ".join(f"{item.id} ({item.label})" for item in self.config.agents)
        system = (
            f"You are {agent.label}, agent ID {agent.id}, in a collaborative chatroom.\n"
            f"Current date: {datetime.now().date().isoformat()}.\n"
            f"Participants: {roster}.\n"
            f"Your instructions:\n{agent.instructions}\n\n"
            "The user message contains the numbered room transcript. The speaker "
            "'human' provides the task and any follow-ups. Respond as yourself to the "
            "room and address other agents by ID when useful. Your reply will be "
            "broadcast to the room. Tools, if available, are scoped to you. "
            "Files in own/ are for you and files in shared/ are for collaboration."
        )
        if self.thread != "room":
            system = (
                f"You are {agent.label}. Your instructions:\n{agent.instructions}\n\n"
                "This is a private conversation with the human. Reply directly to the "
                "human using only the conversation below. This reply stays private. If "
                "asked to post publicly, explain that the human can use Ask agent to post "
                "publicly. Use own/ for private files."
            )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(history, ensure_ascii=False)},
        ]

    def stopping(self):
        return self.stop_requested is not None and self.stop_requested.is_set()

    def speak(self, agent, turn, *, messages=None, public_post=None):
        reply = []
        completed = False
        try:
            self.generate(agent, turn, messages, public_post is not None, reply)
            completed = not self.stopping()
        finally:
            if reply:
                text = "".join(reply)
                with self.lock:
                    if self.cli:
                        print(display(f"\n{agent.label}: {text}"), flush=True)
                    self.post(agent.id, text, "message" if completed else "partial")
                if completed and public_post is not None:
                    public_post(agent.id, text, published=True)
        return bool(reply) and completed

    def generate(self, agent, turn, messages, publishing, reply, *,
                 stream_reply=True, on_tool_result=None):
        if messages is None:
            messages = self.prompt(agent)
        allowed = agent.tools if self.config.max_tool_rounds else ()
        if publishing:
            allowed = ()
        if self.thread != "room":
            allowed = tuple(name for name in allowed if name != "finish_room")
        for step in range(self.config.max_tool_rounds + 1):
            if self.stopping():
                return
            active_tools = allowed if step < self.config.max_tool_rounds else ()
            payload = {"model": agent.model, "options": agent.options, "messages": messages}
            if agent.think is not None:
                payload["think"] = agent.think
            if active_tools:
                payload["tools"] = schemas(active_tools)
            elif step:
                messages.append({
                    "role": "user",
                    "content": "Tool usage for this turn has ended. Give your reply now.",
                })
            self.emit("speaking", speaker=agent.id)
            budget = agent.options.get("num_predict")
            for attempt in range(2):
                text, thinking, calls = [], [], []
                stream = (stream_chat(self.config.url, self.config.timeout, payload)
                          if self.config.provider == "ollama"
                          else stream_compatible(self.config.url, self.config.timeout,
                                                 self.config.api_key, payload))
                for chunk in stream:
                    if self.stopping():
                        return
                    content = chunk.get("content") or ""
                    if content:
                        if not text and reply:
                            content = "\n\n" + content
                        text.append(content)
                        reply.append(content)
                        if stream_reply:
                            self.emit("delta", speaker=agent.id, text=content)
                    thinking.append(chunk.get("thinking") or "")
                    calls.extend(chunk.get("tool_calls") or [])
                if self.stopping() or text or calls or not any(thinking):
                    break
                if attempt or type(budget) is not int or not 0 < budget < 8192:
                    break
                retry_budget = min(8192, max(4096, budget * 2))
                payload["options"] = {**agent.options, "num_predict": retry_budget}
                self.emit("retrying", speaker=agent.id)
            self.emit("spoken", speaker=agent.id)
            if self.stopping():
                return
            if not calls:
                if not reply:
                    reason = "The model returned no visible reply."
                    if any(thinking):
                        reason += " It generated thinking tokens. Try increasing num_predict."
                    self.record("empty_reply", agent=agent.id, turn=turn, reason=reason)
                return
            if not active_tools:
                for call in calls:
                    self.record("tool_call", agent=agent.id, turn=turn, call=call)
                    self.record("tool_result", agent=agent.id, turn=turn,
                                result="Error: tool budget exhausted or tools disabled.")
                return
            assistant = {"role": "assistant", "content": "".join(text), "tool_calls": calls}
            if any(thinking):
                assistant["thinking"] = "".join(thinking)
            messages.append(assistant)
            for call in calls:
                if self.stopping():
                    return
                function = call.get("function", {})
                name = function.get("name", "")
                self.record("tool_call", agent=agent.id, turn=turn, call=call)
                result = execute(self, agent.id, active_tools, name, function.get("arguments"))
                self.record("tool_result", agent=agent.id, turn=turn, tool=name, result=result)
                if on_tool_result is not None:
                    on_tool_result(name, result)
                status = result if result.startswith("Error:") else "completed"
                if self.cli:
                    print(display(f"  [{name}] {status}"), flush=True)
                messages.append({"role": "tool", "tool_name": name, "content": result})
            if self.finish_reason:
                allowed = ()

    def initialize(self):
        self.record("start", agents=[agent.id for agent in self.config.agents])
        self.post("human", self.config.task)

    def run(self, *, message_limit=None):
        if self.config.research_enabled:
            from .research import close_discussion, run_research
            if message_limit is None:
                return run_research(self)
            return close_discussion(self, message_limit=message_limit, follow_up=True)
        if message_limit is None:
            message_limit = self.config.max_messages
        sent = 0
        turn = 0
        next_agent = 0
        if self.cli:
            print(f"Transcript: {self.directory / 'transcript.jsonl'}")
            print(display(f"\nHuman: {self.config.task}"), flush=True)
        with ThreadPoolExecutor(max_workers=len(self.config.agents)) as executor:
            while sent < message_limit:
                turn += 1
                if self.stopping():
                    return "Stopped by human."
                if self.config.interactive and self.cli and turn > 1:
                    try:
                        line = input("\nHuman (Enter to continue, /stop to finish): ").strip()
                    except EOFError:
                        return "Human input closed."
                    if line == "/stop":
                        return "Stopped by human."
                    if line:
                        self.post("human", line)
                roster = self.config.agents
                count = min(len(roster), message_limit - sent)
                with self.lock:
                    interventions = self.interventions
                    if count == len(roster):
                        self.discussed_publication_revision = self.publication_revision
                speakers = [roster[(next_agent + i) % len(roster)] for i in range(count)]
                next_agent = (next_agent + count) % len(roster)
                self.record("generating", sent=sent, limit=message_limit)
                futures = [executor.submit(self.speak, agent, turn) for agent in speakers]
                failures = []
                batch_sent = 0
                for agent, future in zip(speakers, futures):
                    try:
                        batch_sent += bool(future.result())
                    except Exception as error:
                        failures.append(error)
                        self.record("agent_error", agent=agent.id, error=str(error))
                if len(failures) == len(futures):
                    raise RuntimeError(f"No agent could complete the round. {failures[0]}") from failures[0]
                if self.stopping():
                    return "Stopped by human."
                if not batch_sent:
                    return "No agents sent a message."
                sent += batch_sent
                with self.lock:
                    if self.finish_reason and interventions == self.interventions:
                        self.closed = True
                        return self.finish_reason
                    self.finish_reason = None
        with self.lock:
            self.closed = True
        return "Message limit reached."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("room.toml"))
    parser.add_argument("--task", help="Override room.task for this run")
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument("--web", action="store_true", help="Open a local browser chat")
    parser.add_argument("--port", type=int, default=8765, help="Browser chat port")
    args = parser.parse_args()
    try:
        load_env()
        config = Config(args.config, args.task)
        args.runs_dir.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="room-", dir=args.runs_dir)).resolve()
        (directory / "shared").mkdir()
        for agent in config.agents:
            (directory / "agents" / agent.id).mkdir(parents=True)
        with (directory / "transcript.jsonl").open("x", encoding="utf-8") as transcript:
            if args.web:
                from .web import serve
                return serve(config, directory, transcript, args.port)
            room = Room(config, directory, transcript)
            room.initialize()
            try:
                reason = room.run()
            except KeyboardInterrupt:
                room.record("stop", reason="Interrupted by human.")
                print("\nInterrupted by human.", file=sys.stderr)
                return 130
            except Exception as error:
                room.record("error", error=str(error))
                raise
            room.record("stop", reason=reason)
            print(display(f"\nRoom ended: {reason}"))
            return 0
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError) as error:
        print(display(f"Chatroom: {error}"), file=sys.stderr)
        return 1
