"""Translate streaming Chat Completions into the room's message format."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def stream_compatible(url, timeout, api_key, payload):
    messages = []
    call_ids = []
    for message in payload["messages"]:
        role = message["role"]
        outgoing = {"role": role, "content": message.get("content", "")}
        if role == "assistant":
            outgoing["tool_calls"] = []
            call_ids = []
            for call in message.get("tool_calls", []):
                call_id = call["id"]
                call_ids.append(call_id)
                function = call["function"]
                outgoing["tool_calls"].append({
                    "id": call_id, "type": "function",
                    "function": {"name": function["name"],
                                 "arguments": json.dumps(function["arguments"])},
                })
        elif role == "tool":
            outgoing["tool_call_id"] = call_ids.pop(0)
        messages.append(outgoing)

    body = {**payload["options"], "model": payload["model"],
            "messages": messages, "stream": True}
    if payload.get("tools"):
        body["tools"] = payload["tools"]
    request = Request(
        url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    calls = {}
    try:
        with urlopen(request, timeout=timeout) as response:
            for raw in response:
                line = raw.decode().strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise RuntimeError("The API provider returned a streaming error.")
                for choice in chunk.get("choices", []):
                    if choice.get("index", 0) != 0:
                        continue
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        yield {"content": delta["content"]}
                    for part in delta.get("tool_calls") or []:
                        call = calls.setdefault(part["index"], {
                            "id": "", "function": {"name": "", "arguments": ""},
                        })
                        call["id"] += part.get("id") or ""
                        for field, value in part.get("function", {}).items():
                            if field in call["function"]:
                                call["function"][field] += value or ""
                    if choice.get("finish_reason"):
                        if choice["finish_reason"] == "tool_calls":
                            batch = []
                            for index in sorted(calls):
                                call = calls[index]
                                arguments = call["function"]["arguments"]
                                try:
                                    call["function"]["arguments"] = json.loads(arguments)
                                except ValueError:
                                    call["function"]["arguments"] = None
                                batch.append(call)
                            yield {"tool_calls": batch}
                        return
    except HTTPError as error:
        raise RuntimeError(f"API provider returned HTTP {error.code}.") from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError("Cannot complete request to the API provider.") from error
    raise RuntimeError("API provider closed the stream before completion.")
