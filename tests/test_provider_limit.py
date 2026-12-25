"""The model provider's limit (HTTP 429) with the real engine of the image (OpenCode): Lumen shows the
engine's own wait on the run and answers after a short one; a lasting refusal ends in fixed words, with
the provider's message apart, for the run's owner only; a wait longer than a run may stand still
(`taskexec_engine::LIMITS`) is not sat out.

With the engine of the image (`LUMEN_OPENCODE_BIN` or `/usr/local/bin/opencode`) and `LUMEN_TEST_LIMIT_PROVIDER` naming the origin of
tests/provider_limit_stand_in.py on port 443 (the engine's sandbox connects to no other port).
`LUMEN_PROVIDER_LIMIT_OUT` names a file for the task rows the app saw (the stage's browser pictures)."""
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import native_worker
import service_keys
from database import connection
from provider_limit_stand_in import TEXT, WORDS
from test_auth import account
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit

ORIGIN = os.getenv("LUMEN_TEST_LIMIT_PROVIDER", "")
ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"
pytestmark = pytest.mark.skipif(not ORIGIN or not Path(ENGINE).is_file(),
                                reason="needs the engine of the image and the provider stand-in")

LIMITED = ("Der Modellanbieter nimmt gerade keine Anfragen dieses Kontos an: zu viele Anfragen oder das Kontingent ist "
           "aufgebraucht. Später erneut versuchen oder unter Einstellungen → KI und Modelle ein anderes Modell oder einen "
           "anderen Modellanbieter wählen.")


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", ORIGIN)
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(Path(__file__).resolve().parents[1] / "server/skills"))
    return ORIGIN, lambda: httpx.get(ORIGIN + "/_seen", timeout=5).json()


def test_the_engine_waits_and_a_lasting_limit_is_said_in_fixed_words(provider, rust_server):
    origin, requests = provider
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
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], requests(), task["engine_trace"])
    waiting = shown["waiting"]["engine_trace"]["provider"]
    assert waiting["quote"] == WORDS["kurz"] and shown["waiting"]["state"] == "running"
    assert 0 < datetime.fromisoformat(waiting["until"]).timestamp() - started < 30
    assert "provider" not in task["engine_trace"] and [row[1] for row in requests() if row[0] == "kurz"][:2] == [429, 200]

    # A lasting limit: the engine's own retries, then fixed words; the provider's words one masked line apart.
    use("dauer")
    task = watch(submit(client, "Und jetzt?"))
    assert task["state"] == "failed" and task["error"] == LIMITED
    assert task["engine_trace"]["provider"] == {"state": "refused", "quote": "Rate limit reached. Key … was used."}
    assert len([row for row in requests() if row[0] == "dauer"]) > 2
    shown["refused"] = task
    with connection() as db:
        notice = db.execute("SELECT body FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()
    assert notice["body"] == LIMITED and "sk-test" not in json.dumps(dict(notice))

    # The same HTTP status can mean a hard account limit. OpenCode identifies
    # this from the provider error and must not send another paid request.
    use("konto")
    task = watch(submit(client, "Reicht das Guthaben?"))
    quota = "Das Kontingent beim Anbieter ist ausgeschöpft. Bitte prüfe dein Guthaben."
    assert task["state"] == "failed" and task["error"] == quota
    assert task["engine_trace"]["provider"] == {"state": "refused", "quote": None}
    assert [row[1] for row in requests() if row[0] == "konto"] == [429]
    assert "sk-test" not in json.dumps(task, default=str)
    with connection() as db:
        notice = db.execute("SELECT body FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()
    assert notice["body"] == quota and "monthly" not in json.dumps(dict(notice))

    # A wait longer than a run may stand still is not sat out: the run says from when on, at once.
    use("lang")
    started = time.time()
    task = watch(submit(client, "Noch einmal?"))
    assert task["state"] == "failed" and task["error"] == LIMITED and time.time() - started < 60
    later = task["engine_trace"]["provider"]
    assert later["state"] == "refused" and later["quote"] == WORDS["lang"]
    assert datetime.fromisoformat(later["until"]) - datetime.now(timezone.utc) > timedelta(hours=1, minutes=50)
    assert len([row for row in requests() if row[0] == "lang"]) == 1
    shown["later"] = task

    # Each run's engine session counts once in the token usage, with what the engine reported: the
    # stand-in's counters for the answer after the short limit, nothing for the refused runs.
    with connection() as db:
        counted = db.execute("SELECT t.prompt,u.measured,u.input,u.output,u.provider,u.model FROM tasks t JOIN token_usage u "
                             "ON u.user_id=t.actor_id AND u.session=t.engine_session WHERE t.actor_id=%s ORDER BY t.created",
                             (user["id"],)).fetchall()
    assert [tuple(row.values()) for row in counted] == [
        ("Wie geht es?", True, 9, 5, "grenze", "grenze"), ("Und jetzt?", True, 0, 0, "grenze", "grenze"),
        ("Reicht das Guthaben?", True, 0, 0, "grenze", "grenze"),
        ("Noch einmal?", True, 0, 0, "grenze", "grenze")], counted
    if os.getenv("LUMEN_PROVIDER_LIMIT_OUT"):
        Path(os.environ["LUMEN_PROVIDER_LIMIT_OUT"]).write_text(json.dumps(shown, indent=1, default=str))
