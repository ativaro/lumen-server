"""Exercise pinned OpenCode against a synthetic account, without real user context."""

from uuid import uuid4
from server.engine import engine, finish_setup, _setup_lock
import httpx
import time
import sys

identity = uuid4()
if not _setup_lock.acquire(blocking=False):
    sys.exit("NOT VERIFIED: another model connection check is already running.")
try:
    verified = False
    url, password = engine(identity, candidate={})
    with httpx.Client(base_url=url, auth=("opencode", password), timeout=30) as c:
        data = c.get("/config/providers").json()
        models = next(p for p in data["providers"] if p["id"] == "opencode")["models"]
        choices = [
            key
            for key, value in models.items()
            if (value.get("cost") or {}).get("input") == 0 and (value.get("cost") or {}).get("output") == 0
        ]
        defaults = data.get("default", {})
        preferred = defaults.get("opencode")
        if preferred in choices:
            choices.remove(preferred)
            choices.insert(0, preferred)
        print("Available free models:", len(choices), "default:", preferred)
        for model in choices[:3]:
            s = c.post(
                "/session",
                json={
                    "title": "Synthetic server connection test",
                    "permission": [{"permission": "*", "pattern": "*", "action": "deny"}],
                },
            ).json()["id"]
            r = c.post(
                "/session/" + s + "/prompt_async",
                json={
                    "model": {"providerID": "opencode", "modelID": model},
                    "parts": [{"type": "text", "text": "Reply with exactly: Lumen is ready."}],
                },
            )
            r.raise_for_status()
            for _ in range(30):
                messages = c.get("/session/" + s + "/message").json()
                assistant = [m for m in messages if m.get("info", {}).get("role") == "assistant"]
                if assistant and (
                    assistant[-1]["info"].get("error") or assistant[-1]["info"].get("time", {}).get("completed")
                ):
                    break
                time.sleep(1)
            if assistant:
                info = assistant[-1]["info"]
                error = info.get("error") or {}
                print(model, "error:", error.get("name"), "status:", (error.get("data") or {}).get("statusCode"))
                if not error and info.get("time", {}).get("completed"):
                    verified = True
                    print(
                        "PASS real model response:",
                        [p.get("text") for p in assistant[-1].get("parts", []) if p.get("type") == "text"],
                    )
                    break
            c.post("/session/" + s + "/abort")
    if not verified:
        sys.exit("NOT VERIFIED: no successful live model response.")
finally:
    finish_setup(identity)
