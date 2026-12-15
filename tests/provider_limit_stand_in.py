"""A model provider stand-in for tests/test_provider_limit.py: answers like an OpenAI-compatible
endpoint and refuses with HTTP 429 by the first path segment. The engine's sandbox connects only to
port 443, so it runs in its own container with that port published on loopback:

    docker run -d --rm --name lumen-limit-provider -p 127.0.0.1:443:8080 -v "$PWD/tests:/t:ro" \\
        python:3.14-slim-bookworm python /t/provider_limit_stand_in.py

/kurz   the first request is refused with Retry-After 3, every later one answers
/dauer  always rate limited without Retry-After (the engine backs off by itself)
/konto  an exhausted monthly quota is not a temporary rate limit
/lang   always refused with Retry-After 7200
GET /_seen lists the requests so far: [mode, status, path].
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WORDS = {"kurz": "Rate limit reached for requests. Please try again in 3s.",
         "dauer": "Rate limit reached.\nKey sk-test-0123456789abcdefABCDEF was used.",
         "konto": "You have reached your monthly usage limit.\nKey sk-test-0123456789abcdefABCDEF was used.",
         "lang": "Too many requests: the quota resets in 2 hours."}
TEXT = "Der Anbieter antwortet wieder."
seen = []


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, status, body, headers=()):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/_seen":
            return self.send(200, seen)
        self.send(200, {"object": "list", "data": [{"id": "grenze", "object": "model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        mode = self.path.strip("/").split("/")[0]
        if mode not in WORDS:
            return self.send(404, {"error": {"message": "not found"}})
        refused = mode != "kurz" or not any(row[0] == "kurz" for row in seen)
        seen.append([mode, 429 if refused else 200, self.path])
        if refused:
            wait = {"kurz": [("Retry-After", "3")], "lang": [("Retry-After", "7200")]}.get(mode, [])
            return self.send(429, {"error": {"message": WORDS[mode], "type": "rate_limit_error"}}, wait)
        usage = {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}
        if not body.get("stream"):
            return self.send(200, {"id": "c", "object": "chat.completion", "created": int(time.time()), "model": "grenze",
                                   "choices": [{"index": 0, "message": {"role": "assistant", "content": TEXT}, "finish_reason": "stop"}], "usage": usage})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in (({"role": "assistant", "content": TEXT}, None), ({}, "stop")):
            chunk = {"id": "c", "object": "chat.completion.chunk", "created": int(time.time()), "model": "grenze",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **({"usage": usage} if finish else {})}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 8080), Provider).serve_forever()
