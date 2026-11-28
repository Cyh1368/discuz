"""Streaming client for Ollama's native chat API."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def stream_chat(url, timeout, payload):
    request = Request(
        url.rstrip("/") + "/api/chat",
        data=json.dumps({**payload, "stream": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            for line in response:
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama: {chunk['error']}")
                yield chunk.get("message", {})
                if chunk.get("done"):
                    return
    except HTTPError as error:
        detail = error.read(4096).decode(errors="replace")
        raise RuntimeError(f"Ollama HTTP {error.code}: {detail}") from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"Cannot complete request to Ollama at {url}: {error}") from error
    raise RuntimeError("Ollama closed the stream before sending a completion.")
