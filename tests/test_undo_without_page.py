"""„Zurücknehmen“ of a change that no step of a run holds goes on without the page, like her yes and the way back of a step.

The proposal of a run to a note (`proposal_api::undo`), the note that a chat of the inbox handed over (`inbox_chat::undo`) and a
change of a calendar series (`calendar_series::undo`) are each one transaction: a page that is closed, reloaded or put to sleep in
the middle rolled it back, so nothing hung, but her click was lost. It is hers, not the connection's (`telemetry::owned_writes`, which runs every change to its end)."""
import json
from uuid import uuid4

from database import connection
from test_auth import account
from test_calendar_series import change, series
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_woken_after_allowed import leaves_when, until


def slow_write(table, when):
    """The database takes its time over the one write of the way back (the row that matches `when`): the page leaves meanwhile."""
    with connection() as db:
        db.execute(f"CREATE FUNCTION slow_{table}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(3); RETURN NEW; END $$")
        db.execute(f"CREATE TRIGGER slow BEFORE UPDATE ON {table} FOR EACH ROW WHEN ({when}) EXECUTE FUNCTION slow_{table}()")


def asleep():
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event='PgSleep' AND datname=current_database()").fetchone()["n"] > 0


def column(table, name, identity):
    with connection() as db:
        return db.execute(f"SELECT {name} AS value FROM {table} WHERE id=%s", (identity,)).fetchone()["value"]


def goes_on(rust_server, client, path, body, state, before, after):
    """She presses „Zurücknehmen“ and her page leaves while the database is at work; the way back is made all the same."""
    leaves_when(rust_server, client, path, asleep, json.dumps(body).encode() if body is not None else b"")
    assert state() == before, "the request was over before the page left"
    assert until(lambda: state() == after), f"her click was lost: the change stands {state()!r}"


def test_taking_back_a_proposal_goes_on_when_the_page_leaves_in_the_middle(isolated_database, rust_server):
    owner, _ = account()
    document = owner.post("/api/documents", json=dict(title="Original", body="Keep", ai_allowed=True)).json()
    task = owner.post("/api/tasks", json=dict(kind="assistant", prompt="Test", idempotency_key=str(uuid4()))).json()
    proposal = rust_server.post(f"/api/tasks/{task['id']}/proposals", headers=auth(owner), json=dict(document_id=document["id"], document_revision=1, title="Edited", body="Changed")).json()
    assert rust_server.post(f"/api/proposals/{proposal['id']}/approve", headers=auth(owner)).status_code == 200
    slow_write("documents", "NEW.body = 'Keep'")
    goes_on(rust_server, owner, f"/api/proposals/{proposal['id']}/undo", None, lambda: column("documents", "body", document["id"]), "Changed", "Keep")
    assert column("proposals", "state", proposal["id"]) == "undone"


def test_taking_back_what_a_chat_handed_over_goes_on_when_the_page_leaves_in_the_middle(isolated_database, rust_server, monkeypatch, tmp_path):
    owner, user, _ = setup(monkeypatch, tmp_path)
    task = owner.post("/api/inbox/chat", json=dict(area="calendar", operation_id=str(uuid4()), prompt="Explain this view")).json()
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='completed',result='Summary' WHERE id=%s", (task["id"],))
    body = dict(operation_id=str(uuid4()), target="note", title="Reviewed", body="Edited result")
    saved = owner.post(f"/api/inbox/chat/{task['id']}/save", json=body)
    assert saved.status_code == 200, saved.text
    note = saved.json()
    slow_write("documents", "NEW.deleted AND NOT OLD.deleted")
    undo = dict(target="note", operation_id=body["operation_id"], revision=note["revision"])
    goes_on(rust_server, owner, f"/api/inbox/chat/{task['id']}/undo", undo, lambda: column("documents", "deleted", note["id"]), False, True)


def test_taking_back_a_calendar_change_goes_on_when_the_page_leaves_in_the_middle(isolated_database, rust_server):
    client, _, path, body = series()
    url = f"{path}/{body['id']}"
    request = change(body, dict(title="One occurrence moved", start="2026-10-10T15:00:00+02:00", end="2026-10-10T16:00:00+02:00"))
    assert client.patch(url + "/occurrence", json=request).status_code == 200
    slow_write("inbox_calendar_events", "NEW.revision = 3")
    undo = dict(operation_id=request["operation_id"], revision=2)
    goes_on(rust_server, client, url + "/undo", undo, lambda: column("inbox_calendar_events", "revision", body["id"]), 2, 3)
