"""A stand-in for the Claude API on this computer, so tests drive the real agent software at no cost.

`script` gets each request and its number, and returns the blocks "Claude" should answer with. It also answers
what Ollama is asked: which models are installed, and how much text they can hold.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count

TOKENS = {"input_tokens": 1000, "output_tokens": 200}


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def call(name: str, **arguments) -> dict:
    return {"type": "tool_use", "name": name, "input": arguments}


class FakeClaude:
    def __init__(
        self, script: Callable[[dict, int], list[dict]], installed: tuple[str, ...] = (), context=16384
    ):
        self.script, self.installed, self.requests, self.numbers = script, installed, [], count(1)
        self.context = context
        self.sign_ins: set[str] = set()  # what the agent software sent to identify itself
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_HEAD(self):
                self.send_response(200)
                self.send_header("content-length", "0")
                self.end_headers()

            def do_GET(self):
                if self.path == "/api/tags":
                    return self.reply_json({"models": [{"name": name} for name in fake.installed]})
                if self.path == "/api/ps":
                    loaded = [{"name": name, "context_length": fake.context} for name in fake.installed]
                    return self.reply_json({"models": loaded})
                self.reply_json({"data": [], "has_more": False})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if "/v1/messages" not in self.path:
                    return self.reply_json({})
                fake.sign_ins.add(self.headers.get("authorization") or self.headers.get("x-api-key") or "")
                if "count_tokens" in self.path:
                    return self.reply_json({"input_tokens": 1000})
                blocks = [text("ok")]
                if fake.wanted(body):
                    fake.requests.append(body)
                    blocks = fake.script(body, len(fake.requests))
                message = {
                    "id": f"msg_{next(fake.numbers)}",
                    "type": "message",
                    "role": "assistant",
                    "model": body["model"],
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": TOKENS | {"output_tokens": 1},
                }
                stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
                if not body.get("stream"):
                    return self.reply_json(
                        message | {"content": blocks, "stop_reason": stop, "usage": TOKENS}
                    )
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                self.event("message_start", message=message)
                for index, block in enumerate(blocks):
                    if block["type"] == "text":
                        start, delta = text(""), {"type": "text_delta", "text": block["text"]}
                    else:
                        start = block | {"id": f"toolu_{next(fake.numbers)}", "input": {}}
                        delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
                    self.event("content_block_start", index=index, content_block=start)
                    self.event("content_block_delta", index=index, delta=delta)
                    self.event("content_block_stop", index=index)
                self.event("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage=TOKENS)
                self.event("message_stop")
                self.close_connection = True

            def event(self, kind: str, **data):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind} | data)}\n\n".encode())
                self.wfile.flush()

            def reply_json(self, value: dict):
                content = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    @staticmethod
    def wanted(body: dict) -> bool:
        """Claude Code also sends small requests of its own, such as naming the conversation. Skip those."""
        return any(tool.get("name", "").startswith("mcp__desk__") for tool in body.get("tools", []))

    def __enter__(self) -> FakeClaude:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *error) -> None:
        self.server.shutdown()
        self.server.server_close()
