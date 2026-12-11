#!/usr/bin/env python3
"""A stand-in for the isolated OpenCode engine: it takes the launcher's place and receives the same
isolation request (`isolate <spec JSON>`), then answers a few of the engine's HTTP routes."""
import base64
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PASSWORD = os.environ["OPENCODE_SERVER_PASSWORD"]
SESSIONS = {}


def laid():
    """What the profile holds the moment the engine starts: the engine installs its plugin packages from the
    network unless the manifests and the link to the packaged tree are already there."""
    folder = os.path.join(os.environ["HOME"], "config/opencode")
    link = os.path.join(folder, "node_modules")
    found = {"node_modules": os.readlink(link) if os.path.islink(link) else None}
    for name in ("package.json", "package-lock.json"):
        path = os.path.join(folder, name)
        found[name] = open(path).read() if os.path.isfile(path) and not os.path.islink(path) else None
    return found


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, value, status=200):
        raw = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def answer(self):
        expected = "Basic " + base64.b64encode(("opencode:" + PASSWORD).encode()).decode()
        if self.headers.get("Authorization") != expected:
            return self.reply({"error": "unauthorized"}, 401)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0]
        if path == "/global/health":
            return self.reply({"healthy": True})
        if path == "/session" and self.command == "POST":
            title = json.loads(body or b"{}").get("title")
            if title == "second, slowly":
                time.sleep(1.5)  # the real engine needs seconds until a new conversation stands
            # Every conversation starts its own engine here, which counts from one again: a test that needs two names one.
            identity = "ses_second" if title in ("second", "second, slowly") else "ses_fake%d" % (len(SESSIONS) + 1)
            SESSIONS[identity] = {"id": identity, "title": title, "time": {"updated": time.time()}}
            return self.reply(SESSIONS[identity])
        if path.startswith("/session/") and path.count("/") == 2 and self.command == "GET":
            identity = path.split("/")[2]
            if (SESSIONS.get(identity) or {}).get("title") == "slow":
                time.sleep(3)
            return self.reply(SESSIONS.get(identity) or {"id": identity, "time": {"updated": time.time()}})
        if path.endswith("/message") and self.command == "POST":
            return self.reply({"echo": json.loads(body), "config": json.loads(os.environ["OPENCODE_CONFIG_CONTENT"]),
                               "env": {k: os.environ.get(k) for k in ("SHELL", "LUMEN_CODE_MODE", "HOME", "LUMEN_CODE_WORKLOAD_URL", "LUMEN_CODE_WORKLOAD_TOKEN", "PORT", "LUMEN_CODE_RUNTIME_TOKEN")},
                               "start": START, "path": self.path, "profile": PROFILE})
        if path in ("/permission", "/question") and self.command == "GET":
            return self.reply([{"id": "perm1", "sessionID": "ses_fake1"}])
        if path.startswith("/permission/") and self.command == "POST":
            return self.reply({"replied": path, "body": json.loads(body or b"{}")})
        if path == "/event":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            session = next(iter(SESSIONS), "ses_fake1")
            for event in ({"type": "message.updated", "properties": {"sessionID": session, "text": "mine"}},
                          {"type": "message.updated", "properties": {"sessionID": "ses_other", "text": "foreign"}},
                          {"type": "server.secret", "properties": {"sessionID": session}},
                          {"type": "mcp.status.changed", "properties": {"sessionID": session}},
                          {"type": "message.updated", "properties": None},
                          {"type": "session.idle", "properties": {"sessionID": session}}):
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.flush()
            return
        self.reply({"error": "unknown"}, 404)

    do_GET = do_POST = do_DELETE = do_PATCH = answer


if __name__ == "__main__":
    assert sys.argv[1] == "isolate" and len(sys.argv) == 3
    START = json.loads(sys.argv[2])
    PROFILE = laid()
    # The real engine takes seconds to listen; a test that asks meanwhile sets how long.
    time.sleep(json.loads(os.environ["OPENCODE_CONFIG_CONTENT"]).get("start_seconds", 0))
    ThreadingHTTPServer(("127.0.0.1", START["scope"]["port"]), Handler).serve_forever()
