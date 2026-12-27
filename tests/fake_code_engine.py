#!/usr/bin/env python3
"""A stand-in for the isolated OpenCode engine: it takes the launcher's place and receives the same
isolation request (`isolate <spec JSON>`), then answers a few of the engine's HTTP routes."""
import base64
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PASSWORD = os.environ["OPENCODE_SERVER_PASSWORD"]
SESSIONS = {}
# The server asks the engine it starts for the pinned version.
VERSION = json.loads((Path(__file__).resolve().parents[1] / "deploy/engine/upstream.json").read_text())["version"]


def laid():
    """Record any stale V1 dependency files at V2 startup."""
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
        raw = json.dumps(value if self.path == "/api/info" or status != 200 else {"data": value}).encode()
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
        if path == "/api/info":
            return self.reply({"version": VERSION})
        if path == "/api/session" and self.command == "GET":
            return self.reply([])
        if path == "/api/plugin":
            fault = CONFIG.get("plugin_fault")
            if fault == "missing":
                return self.reply([])
            origin = CONFIG["plugins"][-1].removeprefix("file://")
            return self.reply([{"id": "lumen-continuity", "state": {"status": "inactive" if fault == "inactive" else "active"},
                                "source": {"type": "local", "path": "/elsewhere" if fault == "wrong_source" else origin}}])
        if path == "/api/agent":
            return self.reply([{"name": "lumen-code"}])
        if path == "/api/session/active":
            return self.reply({})
        if path == "/api/session" and self.command == "POST":
            # As the engine does: it takes the given name, model, agent and rules.
            info = {**json.loads(body), "time": {"updated": int(time.time()*1000)},
                    "projectID": "project", "location": {"directory": os.environ["LUMEN_CODE_DIRECTORY"]}}
            SESSIONS[info["id"]] = {"info": info, "messages": []}
            return self.reply(info)
        if path == "/api/experimental/session/import":
            saved = json.loads(body)
            SESSIONS[saved["info"]["id"]] = saved
            return self.reply(saved["info"])
        if path.startswith("/api/experimental/session/"):
            sid = path.split("/")[4]
            if path.endswith("/export"):
                return self.reply(SESSIONS[sid])
            if path.endswith("/instructions/entries/lumen") and self.command == "PUT":
                self.server.instruction = json.loads(body)["value"]
                return self.reply({})
        if path == "/api/form":
            return self.reply([])
        if path == "/api/permission/request":
            return self.reply([{"id": "perm1", "sessionID": next(iter(SESSIONS)), "action": "read",
                                "resources": ["x"], "metadata": {}},
                               {"id": "perm9", "sessionID": "ses_other", "action": "foreign"}])
        if path.startswith("/api/session/"):
            sid = path.split("/")[3]
            if sid not in SESSIONS:
                return self.reply({"_tag": "SessionNotFoundError", "sessionID": sid}, 404)
            saved = SESSIONS[sid]
            if path == "/api/session/" + sid:
                if saved["info"].get("title") == "slow":
                    time.sleep(3)
                return self.reply(saved["info"])
            if path.endswith("/permission/perm1/reply"):
                return self.reply({"replied": path, "body": json.loads(body)})
            if path.endswith("/message"):
                return self.reply(saved["messages"][::-1])
            if path.endswith("/prompt") and self.command == "POST":
                prompt = json.loads(body)
                diagnostics = {"echo": prompt, "config": CONFIG, "start": START, "profile": PROFILE,
                               "instruction": self.server.instruction, "path": path,
                               "env": {k: os.environ.get(k) for k in ("SHELL", "LUMEN_CODE_MODE", "HOME",
                                       "LUMEN_CODE_WORKLOAD_URL", "LUMEN_CODE_WORKLOAD_TOKEN", "PORT",
                                       "LUMEN_CODE_RUNTIME_TOKEN", "OPENCODE_DB")}}
                saved["messages"].extend([
                    {**prompt, "type": "user", "time": {"created": 29}},
                    {"id": "msg_reply", "type": "assistant", "time": {"created": 30}, "finish": "stop",
                     "content": [{"type": "text", "text": json.dumps(diagnostics)}]},
                    {"id": "idle", "type": "idle", "time": {"created": 32}, "outcome": "succeeded"}])
                return self.reply({"id": prompt["id"], "sessionID": sid})
        self.reply({"error": "unknown"}, 404)

    do_GET = do_PUT = do_POST = do_DELETE = do_PATCH = answer


if __name__ == "__main__":
    assert sys.argv[1] == "isolate" and len(sys.argv) == 3
    START = json.loads(sys.argv[2])
    PROFILE = laid()
    CONFIG = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
    # The real engine takes seconds to listen; a test that asks meanwhile sets how long.
    time.sleep(CONFIG.get("start_seconds", 0))
    ThreadingHTTPServer(("127.0.0.1", START["scope"]["port"]), Handler).serve_forever()
