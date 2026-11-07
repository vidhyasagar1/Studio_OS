"""A local mock of the Anthropic / OpenAI / OpenAI-compatible HTTP APIs for tests. Binds to 127.0.0.1 only; no real service is
ever contacted by tests that use it. Records every request so tests can assert exactly what was (not) sent."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockLLM:
    def __init__(self):
        self.requests: list[dict] = []
        self.handler = self.anthropic_ok               # callable(path, headers, body) -> (status, headers, bytes) | sleeps
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):                 # keep test output quiet
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(n)
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                headers = {k.lower(): v for k, v in self.headers.items()}
                outer.requests.append({"path": self.path, "headers": headers, "body": body, "raw": raw})
                status, extra, payload = outer.handler(self.path, headers, body)
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()

    # ---- canned behaviours
    @staticmethod
    def anthropic_ok(path, headers, body):
        out = {"id": "msg_1", "type": "message", "model": body.get("model", "m") if body else "m", "stop_reason": "end_turn",
               "content": [{"type": "text", "text": "Hello from the mock."}], "usage": {"input_tokens": 11, "output_tokens": 7}}
        return 200, {"Content-Type": "application/json"}, json.dumps(out).encode()

    @staticmethod
    def openai_ok(path, headers, body):
        out = {"id": "c1", "model": body.get("model", "m") if body else "m",
               "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Hi from the mock."}}],
               "usage": {"prompt_tokens": 5, "completion_tokens": 3}}
        return 200, {"Content-Type": "application/json"}, json.dumps(out).encode()

    @staticmethod
    def fixed(status, obj=None, raw=None, headers=None):
        def h(path, hdrs, body):
            return status, {"Content-Type": "application/json", **(headers or {})}, raw if raw is not None else json.dumps(obj or {}).encode()
        return h

    @staticmethod
    def slow(seconds):
        def h(path, hdrs, body):
            time.sleep(seconds)
            return MockLLM.anthropic_ok(path, hdrs, body)
        return h
