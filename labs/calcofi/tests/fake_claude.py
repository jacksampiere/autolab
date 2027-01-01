"""A stand-in for the Claude API that the real SDK talks to. Makes no paid calls."""

import json

import anthropic
import httpx2


def text(content: str) -> dict:
    return {"type": "text", "text": content}


def tool(name: str, identifier: str = "t1", **arguments: object) -> dict:
    return {"type": "tool_use", "id": identifier, "name": name, "input": arguments}


def thinking(content: str) -> dict:
    return {"type": "thinking", "thinking": content, "signature": "signed"}


def reply(*content: dict, stop: str | None = None, **usage: object) -> httpx2.Response:
    """A streamed response, as the API would send it."""
    if stop is None:
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else None
    counts = {"input_tokens": 10, "output_tokens": 100, **usage}
    message = {
        "id": "msg",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {**counts, "output_tokens": 0},
    }
    events = [{"type": "message_start", "message": message}]
    for index, block in enumerate(content):
        start, deltas = _stream(block)
        position = {"index": index}
        events += [
            {"type": "content_block_start", **position, "content_block": start},
            *({"type": "content_block_delta", **position, "delta": d} for d in deltas),
            {"type": "content_block_stop", **position},
        ]
    delta = {"stop_reason": stop or "end_turn", "stop_sequence": None}
    events += [
        {"type": "message_delta", "delta": delta, "usage": counts},
        {"type": "message_stop"},
    ]
    body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(
        200, content=body.encode(), headers={"content-type": "text/event-stream"}
    )


def _stream(block: dict) -> tuple[dict, list[dict]]:
    if block["type"] == "text":
        return text(""), [{"type": "text_delta", "text": block["text"]}]
    if block["type"] == "tool_use":
        arguments = json.dumps(block["input"])
        half = len(arguments) // 2
        parts = (arguments[:half], arguments[half:])
        deltas = [{"type": "input_json_delta", "partial_json": part} for part in parts]
        return {**block, "input": {}}, deltas
    if block["type"] == "thinking":
        return thinking("") | {"signature": ""}, [
            {"type": "thinking_delta", "thinking": block["thinking"]},
            {"type": "signature_delta", "signature": block["signature"]},
        ]
    return block, []


def failure(status: int, **headers: str) -> httpx2.Response:
    error = {"type": "error", "error": {"type": "api_error", "message": "broken"}}
    return httpx2.Response(status, json=error, headers=headers)


class FakeClaude:
    """Gives prepared replies in order, and keeps the requests it received."""

    def __init__(self, *replies: httpx2.Response):
        self.replies = list(replies)
        self.requests: list[dict] = []
        self.client = anthropic.Anthropic(
            api_key="test-key",
            max_retries=0,
            http_client=anthropic.DefaultHttpxClient(
                transport=httpx2.MockTransport(self._answer)
            ),
        )

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        return self.replies.pop(0)
