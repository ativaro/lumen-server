"""Token usage per account, provider, model and month (`token_usage`, `rust/src/token_usage.rs`).

A run reports the end of its engine session through the debug engine seam (`task["_usage"]`), as
`engine_session::finish` does with the real engine; the overview is the signed-in person's own.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_taskexec import run, submit

MIGRATION = Path(__file__).resolve().parents[1] / "server/migrations/227_token_usage.sql"
COUNTS = {"input": 1200, "output": 300, "reasoning": 40, "cache_read": 5000, "cache_write": 7}


def month(offset=0):
    now = datetime.now(timezone.utc).replace(day=1)
    year, number = divmod(now.year * 12 + now.month - 1 + offset, 12)
    return f"{year:04d}-{number + 1:02d}"


def add(user, session, when, model, **counts):
    values = dict.fromkeys(COUNTS, 0) | counts
    with connection() as db:
        db.execute("INSERT INTO token_usage VALUES(%s,%s,%s::date,%s,%s,true,%s,%s,%s,%s,%s)",
                   (user["id"], session, when + "-01", *model.split("/", 1), *values.values()))


def overview(client):
    response = client.get("/api/token-usage")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_session_counts_once_and_deleting_its_task_keeps_the_sum(monkeypatch, isolated_database, rust_server):
    client, user = account()
    assert overview(client) == {"current": month(), "rows": []}

    def respond(task):
        # The same session reported twice (as a repeated end of the same session would) counts once;
        # a refused session (HTTP 429) counts with what the engine reported; one without a report counts unmeasured.
        task["_usage"]("ses_answer", COUNTS, "anbieter/modell-a")
        task["_usage"]("ses_answer", COUNTS, "anbieter/modell-a")
        task["_usage"]("ses_refused", dict.fromkeys(COUNTS, 0), "anbieter/modell-a")
        task["_usage"]("ses_unknown", None, "anbieter/modell-a")
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client)
    assert run(identity)["state"] == "completed"
    expected = [dict(COUNTS, month=month(), provider="anbieter", model="modell-a", sessions=3, measured=2)]
    assert overview(client)["rows"] == expected
    with connection() as db:
        db.execute("DELETE FROM outbox WHERE task_id=%s", (identity,))
        db.execute("DELETE FROM tasks WHERE id=%s", (identity,))
    assert overview(client)["rows"] == expected


def test_models_months_and_accounts_stay_apart(isolated_database, rust_server):
    client, user = account()
    other_client, other = account()
    add(user, "a1", month(), "anbieter/modell-a", input=10, output=1)
    add(user, "a2", month(), "anbieter/modell-a", input=5, cache_read=2)
    add(user, "b1", month(), "lokal/modell-b", input=1_000_000)
    add(user, "c1", month(-1), "anbieter/modell-a", output=7)
    add(user, "old", month(-13), "anbieter/modell-a", input=99)
    add(other, "x1", month(), "anbieter/modell-a", input=123)
    rows = overview(client)["rows"]
    assert [(r["month"], r["provider"], r["model"], r["sessions"], r["input"]) for r in rows] == [
        (month(), "lokal", "modell-b", 1, 1_000_000), (month(), "anbieter", "modell-a", 2, 15),
        (month(-1), "anbieter", "modell-a", 1, 0)]
    assert rows[1]["cache_read"] == 2 and rows[2]["output"] == 7
    assert [(r["sessions"], r["input"]) for r in overview(other_client)["rows"]] == [(1, 123)]
    # The app may only add its own rows and read them; it can neither change nor remove one.
    with connection(other["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM token_usage").fetchone()["n"] == 1
    for forbidden, error in [("UPDATE token_usage SET input=0", psycopg.errors.InsufficientPrivilege),
                             ("DELETE FROM token_usage", psycopg.errors.InsufficientPrivilege),
                             (f"INSERT INTO token_usage VALUES('{user['id']}','forged','2026-11-01','a','b',true,1,1,1,1,1)",
                              psycopg.errors.InsufficientPrivilege)]:
        with connection(other["id"]) as db, pytest.raises(error):
            db.execute(forbidden)

def test_backfill_adds_rows_once_from_stored_counters_and_changes_no_task(isolated_database, rust_server):
    client, user = account()
    created = datetime.now(timezone.utc) - timedelta(days=40)
    message = {"input": 100, "output": 20, "reasoning": 3, "cache": {"read": 50, "write": 4}}
    native = native_worker.running_task(user, state="completed", created=created, engine_session="ses_native",
                                        engine_trace=Jsonb({"model": "anbieter/modell-a", "usage": [message, message],
                                                            "learning": {"model": "anbieter/modell-a", "usage": [message]}}))
    watch = native_worker.running_task(user, state="completed", created=created, model="lokal/modell-b",
                                       engine_trace=Jsonb({"watch_usage": {"ses_w1": COUNTS, "ses_w2": None}}))
    plain = native_worker.running_task(user, state="completed", engine_trace=Jsonb({"model": "anbieter/modell-a"}))
    with connection() as db:
        before = db.execute("SELECT id,engine_trace,updated FROM tasks ORDER BY id").fetchall()
    backfill = MIGRATION.read_text().split("-- Backfill", 1)[1].split("\n", 1)[1]
    for _ in range(2):
        with connection() as db:
            db.execute(backfill)
    with connection() as db:
        rows = db.execute("SELECT session,month,provider,model,measured,input,output,reasoning,cache_read,cache_write "
                          "FROM token_usage ORDER BY session").fetchall()
        assert db.execute("SELECT id,engine_trace,updated FROM tasks ORDER BY id").fetchall() == before
    old = created.date().replace(day=1)
    assert [tuple(r.values()) for r in rows] == [
        (f"learning:{native['id']}", old, "anbieter", "modell-a", True, 100, 20, 3, 50, 4),
        ("ses_native", old, "anbieter", "modell-a", True, 200, 40, 6, 100, 8),
        ("ses_w1", old, "lokal", "modell-b", True, *COUNTS.values()),
        ("ses_w2", old, "lokal", "modell-b", False, 0, 0, 0, 0, 0)]
    assert plain["id"] and watch["id"]
    shown = overview(client)["rows"]
    assert [(r["month"], r["model"], r["sessions"], r["measured"]) for r in shown] == [
        (old.strftime("%Y-%m"), "modell-b", 2, 1), (old.strftime("%Y-%m"), "modell-a", 2, 2)]
