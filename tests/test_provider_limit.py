"""The model provider's limit (HTTP 429) with the real engine of the image (OpenCode): Lumen shows the
engine's own wait on the run and answers after a short one; a lasting refusal ends in fixed words, with
the provider's message apart, for the run's owner only; a wait past the run's time is not sat out.

Only in the image (`/usr/local/bin/opencode`); the provider is a loopback stand-in in this process.
`LUMEN_PROVIDER_LIMIT_OUT` names a file for the task rows the app saw (the stage's browser pictures)."""
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import native_worker
import service_keys
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit

pytestmark = pytest.mark.skipif(os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") != "1" or not Path("/usr/local/bin/opencode").is_file(),
                                reason="needs the engine of the image")

LIMITED = ("Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an: zu viele Anfragen oder das Kontingent ist "
           "aufgebraucht. Später erneut versuchen oder unter Einstellungen → KI & Modelle ein anderes Modell oder einen "
           "anderen Modellanbieter wählen.")
WORDS = {"kurz": "Rate limit reached for requests. Please try again in 3s.",
         "dauer": "You have reached your monthly usage limit.\nKey sk-test-0123456789abcdefABCDEF was used.",
         "lang": "Too many requests: the quota resets in 2 hours."}


@pytest.fixture
def provider(monkeypatch):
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
            self.send(200, {"object": "list", "data": [{"id": "grenze", "object": "model"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            mode = self.path.strip("/").split("/")[0]
            refused = mode != "kurz" or not any(row[0] == "kurz" for row in seen)
            seen.append((mode, 429 if refused else 200, time.time()))
            if refused:
                wait = {"kurz": [("Retry-After", "3")], "lang": [("Retry-After", "7200")]}.get(mode, [])
                return self.send(429, {"error": {"message": WORDS[mode], "type": "rate_limit_error"}}, wait)
            text = "Der Anbieter antwortet wieder."
            if not body.get("stream"):
                return self.send(200, {"id": "c", "object": "chat.completion", "created": int(time.time()), "model": "grenze",
                                       "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                                       "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (({"role": "assistant", "content": text}, None), ({}, "stop")):
                chunk = {"id": "c", "object": "chat.completion.chunk", "created": int(time.time()), "model": "grenze",
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                         **({"usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14}} if finish else {})}
                self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", origin)
    yield origin, seen
    server.shutdown()


def test_the_engine_waits_and_a_lasting_limit_is_said_in_fixed_words(provider, rust_server):
    origin, seen = provider
    client, user = account()
    shown = {}

    def use(mode):
        service_keys.store_provider(user["id"], dict(provider="grenze", api_key="synthetic-only-key", base_url=f"{origin}/{mode}/v1", model="grenze/grenze"))

    def watch(identity):
        """Runs the task in the worker and keeps what the app shows of it while it waits."""
        # The release binary runs a task only from its queue job, as the worker does.
        assert native_worker.step("outbox")["dispatched"] == 1
        done = threading.Thread(target=native_worker.drain, args=("default",))
        done.start()
        while done.is_alive():
            row = client.get(f"/api/tasks/{identity}").json()
            if (row.get("engine_trace") or {}).get("provider", {}).get("state") == "waiting":
                shown.setdefault("waiting", row)
            time.sleep(0.3)
        done.join()
        return client.get(f"/api/tasks/{identity}").json()

    # A short limit: the engine waits as the provider says, the run shows until when, then answers.
    use("kurz")
    started = time.time()
    task = watch(submit(client, "Wie geht es?"))
    assert task["state"] == "completed" and task["result"] == "Der Anbieter antwortet wieder.", task["error"]
    waiting = shown["waiting"]["engine_trace"]["provider"]
    assert waiting["quote"] == WORDS["kurz"] and shown["waiting"]["state"] == "running"
    assert 0 < datetime.fromisoformat(waiting["until"]).timestamp() - started < 30
    assert "provider" not in task["engine_trace"] and [row[1] for row in seen if row[0] == "kurz"][:2] == [429, 200]

    # A lasting limit: the engine's own retries, then fixed words; the provider's words one masked line apart.
    use("dauer")
    task = watch(submit(client, "Und jetzt?"))
    assert task["state"] == "failed" and task["error"] == LIMITED
    assert task["engine_trace"]["provider"] == {"state": "refused", "quote": "You have reached your monthly usage limit. Key … was used."}
    assert len([row for row in seen if row[0] == "dauer"]) > 2
    shown["refused"] = task
    with connection() as db:
        notice = db.execute("SELECT body FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()
    assert notice["body"] == LIMITED and "monthly" not in json.dumps(dict(notice))

    # A wait past the run's time is not sat out: the run says from when on, at once.
    use("lang")
    started = time.time()
    task = watch(submit(client, "Noch einmal?"))
    assert task["state"] == "failed" and task["error"] == LIMITED and time.time() - started < 60
    later = task["engine_trace"]["provider"]
    assert later["state"] == "refused" and later["quote"] == WORDS["lang"]
    assert datetime.fromisoformat(later["until"]) - datetime.now(timezone.utc) > timedelta(hours=1, minutes=50)
    assert len([row for row in seen if row[0] == "lang"]) == 1
    shown["later"] = task
    if os.getenv("LUMEN_PROVIDER_LIMIT_OUT"):
        Path(os.environ["LUMEN_PROVIDER_LIMIT_OUT"]).write_text(json.dumps(shown, indent=1, default=str))
