"""A connected desktop counts as the person for 30 days from her last confirmation (Zielbild, decision 13).

Afterwards nothing is signed out or locked: Lumen answers as before and only proposes, until she confirms with one
click in her browser. Connections that exist when this arrives start their 30 days then (migration 296).
"""
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import database
import native_worker
import tool_dispatch
from accounts import no_quiet
from database import connection
from gateway_app import app
from test_auth import account
from test_desktop_app_session import RENEW
from test_desktop_seat import app_session, asked, bearer, listed, pair, send, task
from test_paired_computer import pc, refused as barred, run, woken_by
from test_project_collections import create
from test_tool_rights import notes

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
OVER = "Die Bestätigung dieses Geräts ist abgelaufen"


def lapse(device):
    with connection() as db:
        db.execute("UPDATE devices SET confirmed_until=now()-interval '1 second' WHERE id=%s", (device,))


def row(device):
    with connection() as db:
        return db.execute("""SELECT token_hash,seat_hash,permissions_revision,revoked,confirmed_until,
            confirmed_until-now() AS left_over FROM devices WHERE id=%s""", (device,)).fetchone()


def thirty_days(left):
    return timedelta(days=30, minutes=-5) < left <= timedelta(days=30)


def sent(credential, **extra):
    answered = send(bearer(credential), **extra)
    assert answered.status_code == 200, answered.text
    return task(answered.json()["id"])


def test_after_thirty_days_the_desktop_still_answers_and_only_proposes(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    device = desktop["device_id"]
    # Connecting is her confirmation.
    assert thirty_days(row(device)["left_over"])
    assert sent(desktop["seat_token"])["watched"] is True
    project = create(owner, "Projekt")
    window, session = app_session(bearer(desktop["seat_token"]), user, desktop)
    assert asked(owner, window, project)["watched"] is True
    lapse(device)
    # The conversation is taken as before; nobody counts as watching it, and the task says why.
    mine = sent(desktop["seat_token"])
    assert mine["watched"] is False and mine["initiator_id"] is None and mine["asked"] is True
    assert mine["device_confirmation_expired"] is True and mine["device_key_missing"] is False
    # So does a window that was signed in while it still counted: no new sign-in, no sign-out.
    theirs = asked(owner, window, project)
    assert theirs["watched"] is False and theirs["device_confirmation_expired"] is True and theirs["device_key_missing"] is False
    assert window.get("/api/me").status_code == 200
    assert bearer(desktop["token"]).post(RENEW, json={"app": "projects", "session_hash": session}).status_code == 200
    again, _ = app_session(bearer(desktop["seat_token"]), user, desktop, "code")
    assert again.get("/api/me").status_code == 200
    # Her yes over the desktop does not count either, and is told why and where it does.
    for path in (f"/bridge/tasks/{mine['id']}/approvals/proposal/{uuid4()}", f"/bridge/tasks/{mine['id']}/approvals/call/{uuid4()}"):
        denied = bearer(desktop["seat_token"]).post(path, json={"allow": True})
        assert denied.status_code == 403 and OVER in denied.json()["detail"] and "unter Geräte" in denied.json()["detail"], denied.text
    # A program with the device token and her browser are what they were.
    program = sent(desktop["token"])
    assert program["watched"] is False and program["device_confirmation_expired"] is False and program["device_key_missing"] is False
    typed = owner.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()))).json()
    assert task(typed["id"])["watched"] is True and task(typed["id"])["device_confirmation_expired"] is False
    shown = listed(owner, device)
    assert shown["confirmation_expired"] is True and shown["confirmed_until"] and shown["revoked"] is False
    # A desktop without a key has nothing to confirm.
    without = listed(owner, pair(owner, seat=None)["device_id"])
    assert without["confirmed_until"] is None and without["confirmation_expired"] is False


def test_one_click_in_her_browser_counts_again_without_disconnecting(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    device = desktop["device_id"]
    project = create(owner, "Projekt")
    window, _ = app_session(bearer(desktop["seat_token"]), user, desktop)
    lapse(device)
    before = row(device)
    assert sent(desktop["seat_token"])["watched"] is False
    path = f"/api/devices/{device}/confirm"
    # Neither the desktop itself (a window of it, its key, its token) nor another account confirms.
    for client in (window, bearer(desktop["seat_token"]), bearer(desktop["token"])):
        denied = client.post(path, json={})
        assert denied.status_code in (401, 403), (denied.status_code, denied.text)
    assert account()[0].post(path, json={}).status_code == 404
    assert row(device)["confirmed_until"] == before["confirmed_until"]
    confirmed = owner.post(path, json={})
    assert confirmed.status_code == 200 and set(confirmed.json()) == {"id", "confirmed_until"}, confirmed.text
    after = row(device)
    assert thirty_days(after["left_over"])
    # The date moved and nothing else: the same token, key, rights and sessions.
    for name in ("token_hash", "seat_hash", "permissions_revision", "revoked"):
        assert after[name] == before[name], name
    mine = sent(desktop["seat_token"])
    assert mine["watched"] is True and mine["device_confirmation_expired"] is False and mine["initiator_id"] == user["id"]
    assert asked(owner, window, project)["watched"] is True
    assert listed(owner, device)["confirmation_expired"] is False
    # Confirmed early, the 30 days run from this click; a new connection is a confirmation too.
    with connection() as db:
        db.execute("UPDATE devices SET confirmed_until=now()+interval '2 days' WHERE id=%s", (device,))
    assert owner.post(path, json={}).status_code == 200 and thirty_days(row(device)["left_over"])
    lapse(device)
    assert sent(pair(owner, target=device)["seat_token"])["watched"] is True and thirty_days(row(device)["left_over"])
    # Nothing to confirm without a key or after disconnecting.
    assert owner.post(f"/api/devices/{pair(owner, seat=None)['device_id']}/confirm", json={}).status_code == 404
    assert owner.delete("/api/devices/" + device).status_code == 200
    assert owner.post(path, json={}).status_code == 404


def test_a_change_of_a_conversation_without_a_current_confirmation_waits_for_her_yes(isolated_database):
    """Nobody watches it, so the change follows the level of its area like that of any run nobody watches (`acts::hold`):
    it is held for her yes. The reason and the click come with the rules the run reads (`acts::CONFIRMATION_EXPIRED`)."""
    client, user = account()
    lapsed = native_worker.running_task(user, watched=False, device_confirmation_expired=True)
    held = tool_dispatch.invoke(lapsed, "lumen_notes_create", dict(title="Direkt", body="x"))
    assert held["done"] is False and "setting for this area" in held["status"], held
    assert notes(user, "Direkt") == 0
    allowed = client.post(f"/api/acts/{held['act']}/decision", json=dict(allow=True))
    assert allowed.status_code == 200 and allowed.json()["state"] == "done", allowed.text
    assert notes(user, "Direkt") == 1


def test_the_rules_of_a_run_nobody_watches_name_the_lapsed_confirmation_and_the_click():
    text = (Path(__file__).parents[1] / "rust/src/acts.rs").read_text()
    rule = next(line for line in text.splitlines() if line.startswith("pub(crate) const CONFIRMATION_EXPIRED"))
    for part in ("30 Tage", "im Browser unter Geräte", "Für 30 Tage bestätigen", "ohne Rückfrage", "trennen muss sie nichts"):
        assert part in rule, part
    assert "Verbindung wiederherstellen" not in rule


def running(credential, **extra):
    """A question over this credential of the desktop, as the worker takes it up."""
    with connection() as db:
        return db.execute("""UPDATE tasks SET state='running',tools_enabled=true,lease_until=now()+interval '10 minutes'
            WHERE id=%s RETURNING *""", (sent(credential, **extra)["id"],)).fetchone()


def finish(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort',lease_until=NULL WHERE id=%s", (identity,))


def confirm(owner, device):
    assert owner.post(f"/api/devices/{device}/confirm", json={}).status_code == 200


def test_after_she_confirmed_again_a_wake_of_that_conversation_reaches_her_computer(isolated_database, rust_server, monkeypatch):
    """Her click reaches back (decision of 09.12.2026), also to a wake set while it was over; a program's turn does not."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = account()
    no_quiet(owner)
    desktop = pair(owner)
    device = desktop["device_id"]
    pair(owner)  # another desktop of hers that counts says nothing about this one
    lapse(device)
    then = running(desktop["seat_token"])
    assert then["asked"] and not then["watched"] and then["device_confirmation_expired"]
    woken = woken_by(then)
    # The same, and then a program began a turn in that conversation and had the wake set.
    first = running(desktop["seat_token"])
    finish(first["id"])
    program = running(desktop["token"], parent_id=str(first["id"]))
    assert program["conversation_id"] == first["conversation_id"] and not program["device_confirmation_expired"]
    theirs = woken_by(program)
    with pc(rust_server, desktop) as host:
        barred(woken, device, "Programm")
        confirm(owner, device)
        assert run(woken, device)["exit_code"] == 0
        barred(theirs, device, "Programm")
        # Only while the desktop counts as her: over again, or without her key, the question counts no more.
        lapse(device)
        barred(woken, device, "Programm")
        confirm(owner, device)
        with connection() as db:
            db.execute("UPDATE devices SET seat_hash=NULL WHERE id=%s", (device,))
        barred(woken, device, "Programm")
        assert len(host.requests) == 1


def exported(owner):
    """A desktop whose programs may only give Lumen tasks: no notes, no mail, no files."""
    made = owner.post("/api/devices", json={"name": "Programm", "capabilities": ["tasks"]})
    assert made.status_code == 200, made.text
    return made.json()


def test_what_a_program_has_woken_keeps_to_the_rights_of_its_desktop(isolated_database, rust_server):
    """The token a program holds is no word of hers: what it has woken may no more than its own turn, nor what that wakes."""
    owner, _ = account()
    no_quiet(owner)
    note = owner.post("/api/documents", json=dict(kind="note", title="Frist", body="Vertrag endet bald", ai_allowed=True)).json()

    def read(turn):
        return tool_dispatch.invoke(turn, "lumen_notes_read", {"id": note["id"]})["body"]

    token = exported(owner)["token"]
    # A refused call ends the tools of its turn, so each turn is one of its own.
    for turn in (running(token), woken_by(running(token)), woken_by(woken_by(running(token)))):
        with pytest.raises(HTTPException):
            read(turn)
    # What she asked herself has her rights when it is woken, as before.
    assert read(woken_by(running(pair(owner)["seat_token"]))) == "Vertrag endet bald"


def test_a_program_wakes_nothing_more_once_she_has_disconnected_its_desktop(isolated_database, rust_server):
    owner, _ = account()
    no_quiet(owner)
    desktop = exported(owner)
    program = running(desktop["token"])
    at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    wake = tool_dispatch.invoke(program, "lumen_wake", {"action": "set", "titel": "Nachsehen", "auftrag": "Sieh nach.", "at": at})
    finish(program["id"])
    assert owner.delete(f"/api/devices/{desktop['id']}").status_code == 200
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (wake["id"],))
    native_worker.routine_tick(datetime.now(timezone.utc))
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (wake["id"],)).fetchone()["n"] == 0
        stopped = db.execute("SELECT enabled,project_error,revision FROM routines WHERE id=%s", (wake["id"],)).fetchone()
        told = db.execute("SELECT title,body FROM notifications WHERE source_key=%s", (f"wake.stopped:{wake['id']}",)).fetchall()
    # She learns once that it stopped and what to do, instead of waiting for it in vain.
    assert not stopped["enabled"] and "neues Gespräch" in stopped["project_error"]
    assert [(notice["title"], notice["body"]) for notice in told] == [("„Nachsehen“ angehalten", stopped["project_error"])]
    again = owner.patch(f"/api/routines/{wake['id']}", json={"enabled": True, "revision": stopped["revision"]})
    assert again.status_code == 403 and "neues Gespräch" in again.json()["detail"]


def test_lumen_promises_no_wake_where_nothing_is_woken_any_more(isolated_database, rust_server):
    """She goes on by herself in a conversation a program began on a desktop she has disconnected since."""
    owner, _ = account()
    no_quiet(owner)
    desktop = exported(owner)
    program = running(desktop["token"])
    finish(program["id"])
    wake = {"action": "set", "titel": "Morgen", "auftrag": "Erinnere sie.", "at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    def hers(parent):
        made = owner.post("/api/tasks", json=dict(prompt="Erinnere mich.", idempotency_key=str(uuid4()), **parent))
        assert made.status_code == 200, made.text
        with connection() as db:
            turn = db.execute("""UPDATE tasks SET state='running',tools_enabled=true,lease_until=now()+interval '10 minutes'
                WHERE id=%s RETURNING *""", (made.json()["id"],)).fetchone()
        assert turn["watched"] and turn["tool_device_id"] is None
        return turn

    there = {"parent_id": str(program["id"])}
    kept = hers(there)
    made = tool_dispatch.invoke(kept, "lumen_wake", wake)
    rest = tool_dispatch.invoke(kept, "lumen_wake", {**wake, "titel": "Ruhe", "ruhe_durch": [],
        "bis": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()})
    finish(kept["id"])
    assert owner.delete(f"/api/devices/{desktop['id']}").status_code == 200
    # A refused call ends the tools of its turn, so each is one of its own.
    for call in (wake, {"action": "change", "id": made["id"], "titel": "Übermorgen"}):
        turn = hers({"parent_id": str(kept["id"])})
        kept = turn
        with pytest.raises(HTTPException, match="neues Gespräch"):
            tool_dispatch.invoke(turn, "lumen_wake", call)
        finish(turn["id"])
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM routines").fetchone()["n"] == 2
    # A quiet time wakes nobody, so it can still be changed.
    kept = hers({"parent_id": str(kept["id"])})
    tool_dispatch.invoke(kept, "lumen_wake", {"action": "change", "id": rest["id"], "titel": "Ruhe am Abend"})
    finish(kept["id"])
    # What is set can still be ended there, and a new conversation takes the reminder.
    tool_dispatch.invoke(hers({"parent_id": str(kept["id"])}), "lumen_wake", {"action": "end", "id": made["id"]})
    assert tool_dispatch.invoke(hers({}), "lumen_wake", wake)["id"] != made["id"]


def test_an_event_from_outside_stops_a_wake_there_and_she_learns_it_once(isolated_database, rust_server, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    no_quiet(owner)
    desktop = exported(owner)
    program = running(desktop["token"])
    wake = tool_dispatch.invoke(program, "lumen_wake", {"action": "set", "titel": "Klingel", "auftrag": "Sieh nach.", "on": "external"})
    finish(program["id"])
    saved = next(r for r in owner.get("/api/routines").json() if r["id"] == wake["id"])
    key = owner.post(f"/api/routines/{wake['id']}/event-key", json={"revision": saved["revision"]}).json()
    assert owner.delete(f"/api/devices/{desktop['id']}").status_code == 200
    remote, sender = TestClient(app), {"Authorization": "Bearer " + key["token"]}
    for bell in ("bell-1", "bell-2"):
        # An ended wake answers like a wrong key.
        assert remote.post(urlsplit(key["url"]).path, json={"id": bell, "event": "klingel", "data": {}}, headers=sender).status_code == 401
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (wake["id"],)).fetchone()["n"] == 0
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (wake["id"],)).fetchone()["enabled"]
        told = db.execute("SELECT title,body FROM notifications WHERE source_key=%s", (f"wake.stopped:{wake['id']}",)).fetchall()
    assert [notice["title"] for notice in told] == ["„Klingel“ angehalten"] and "neues Gespräch" in told[0]["body"]


def test_a_repeat_of_what_she_asked_while_it_was_over_is_watched_once_she_confirmed(isolated_database, rust_server):
    owner, user = account()
    desktop = pair(owner)
    device = desktop["device_id"]
    project = create(owner, "Projekt")
    window, _ = app_session(bearer(desktop["seat_token"]), user, desktop)

    def repeated(row):
        finish(row["id"])
        current = owner.get(f"/api/tasks/{row['id']}").json()
        made = owner.post(f"/api/tasks/{row['id']}/rerun", json=dict(revision=current["revision"], request_id=str(uuid4())))
        assert made.status_code == 200, made.text
        finish(made.json()["id"])
        return task(made.json()["id"])

    lapse(device)
    typed = sent(desktop["seat_token"])
    in_project = asked(owner, window, project)  # a question in a project, from a window of the desktop
    program = sent(desktop["token"])
    for row in (typed, in_project):
        assert row["device_confirmation_expired"] is True and repeated(row)["watched"] is False
    confirm(owner, device)
    for row in (typed, in_project):
        again = repeated(row)
        assert again["watched"] is True and again["asked"] is True and again["initiator_id"] == user["id"]
    assert repeated(program)["watched"] is False


@pytest.fixture
def before_296(monkeypatch, request):
    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name >= "296":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))

    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def test_existing_connections_start_their_thirty_days_with_the_update(before_296):
    device = uuid4()
    stored = "SELECT xmin::text AS written,pg_relation_filenode('devices') AS file,to_jsonb(d)-'confirmed_until' AS row FROM devices d"
    with connection() as db:
        db.execute("SET session_replication_role=replica")  # the row alone, without its account
        db.execute("INSERT INTO devices(id,user_id,name,token_hash,seat_hash,created) VALUES(%s,%s,'Seit Langem',%s,%s,now()-interval '200 days')",
                   (device, uuid4(), hashlib.sha256(b"t").hexdigest(), hashlib.sha256(b"s").hexdigest()))
    with connection() as db:
        before = db.execute(stored).fetchone()
    with connection() as db:
        db.execute((MIGRATIONS / "296_desktop_confirmed.sql").read_text())
    with connection() as db:
        assert db.execute(stored).fetchone() == before, "an existing row or its table was rewritten"
        assert thirty_days(db.execute("SELECT confirmed_until-now() AS left_over FROM devices WHERE id=%s", (device,)).fetchone()["left_over"])


@pytest.mark.parametrize("path", ["answer", "expiry", "dependent", "disconnect before answer",
                                   "disconnect before expiry", "disconnect before tick"])
def test_a_program_card_never_outlives_the_rights_of_its_desktop(isolated_database, rust_server, path):
    from test_woken_after_allowed import lapse as expire_card, turns, wakes

    owner, user = account()
    no_quiet(owner)
    desktop = owner.post("/api/devices", json=dict(name="Programm", capabilities=["tasks", "notes", "projects"])).json()
    program = running(desktop["token"])
    if path == "dependent":
        parent = native_worker.running_task(user, watched=False)
        project = tool_dispatch.invoke(parent, "lumen_project_create", dict(title="Umzug"))
        finish(parent["id"])
        card = tool_dispatch.invoke(program, "lumen_project_task_create", dict(project_id=project["id"], title="Packen"))
    else:
        card = tool_dispatch.invoke(program, "lumen_project_create", dict(title="Frist"))
    assert card["done"] is False
    finish(program["id"])
    if path == "disconnect before tick":
        expire_card(program)
        assert wakes(program) == [dict(over=False)]
    if path.startswith("disconnect"):
        assert owner.delete(f"/api/devices/{desktop['id']}").status_code == 200
    if path.endswith("expiry"):
        expire_card(program)
    if path.endswith("answer"):
        reply = owner.post(f"/api/acts/{card['act']}/decision", json=dict(allow=True))
        assert reply.json()["state"] == ("done" if path == "answer" else "failed")
    if path == "dependent":
        owner.post(f"/api/acts/{project['act']}/decision", json=dict(allow=False)).raise_for_status()
    native_worker.routine_tick()
    native_worker.routine_tick()
    with connection() as db:
        made = db.execute("SELECT id FROM project_collections WHERE id=%s", (card["id"],)).fetchone()
    assert bool(made) == (path == "answer")
    if path.startswith("disconnect"):
        assert len(turns(program)) == 1
        assert wakes(program) == ([dict(over=True)] if path == "disconnect before tick" else [])
        if path != "disconnect before answer":
            with connection() as db:
                assert db.execute("SELECT decided=expires AS expired FROM acts WHERE id=%s", (card["act"],)).fetchone()["expired"]
    else:
        _, after = turns(program)
        assert str(after["tool_device_id"]) == desktop["id"]
