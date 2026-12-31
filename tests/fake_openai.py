"""Scriptable fake OpenAI server on 127.0.0.1 for tests."""
from __future__ import annotations

import json
import threading
import time

from harness.loopback import ThreadingHTTPServer
from http.server import BaseHTTPRequestHandler

_DONE = b"data: [DONE]\n\n"


class FakeOpenAI:
    def __init__(self):
        self.requests: list[dict] = []
        self._reply = None
        self._delay = 0.0
        self._interval = 0.0
        self._info: dict = {"data": []}
        self._server = None

    def reply(self, fn):
        self._reply = fn

    def delay(self, x):
        self._delay = x

    def interval(self, s):
        self._interval = s

    def info(self, d):
        self._info = d

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, payload):
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                try:
                    if self.path in ("/v1/models", "/v1/model/info"):
                        self._send(200, fake._info)
                    else:
                        self._send(404, {"error": "not found"})
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def do_POST(self):
                try:
                    if self.path != "/v1/chat/completions":
                        self._send(404, {"error": "not found"})
                        return
                    n = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(n) if n else b""
                    body = json.loads(raw) if raw else {}
                    fake.requests.append({
                        "path": self.path, "method": "POST",
                        "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body,
                    })
                    num = len(fake.requests)
                    d = fake._delay
                    time.sleep(d(num, body) if callable(d) else d)
                    if fake._reply is None:
                        self._send(500, {"error": "no reply set"})
                        return
                    out = fake._reply(body)
                    if isinstance(out, list):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        for i, chunk in enumerate(out):
                            if i:
                                time.sleep(fake._interval)
                            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                            self.wfile.flush()
                        self.wfile.write(_DONE)
                        self.wfile.flush()
                    else:
                        self._send(200, out)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()
