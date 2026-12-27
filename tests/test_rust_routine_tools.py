"""Routines use one native core across the app, task tools and paired MCP."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from rust_tool_fixture import drive_tools as drive_tools, invoke, receipt, running
import tool_dispatch as assistant_tools
import paired_mcp as mcp
import native_tool as rust_tools
from database import connection
from paired_mcp import token_user
from accounts import no_quiet
from native_worker import running_task
from test_auth import account
from test_inbox import setup
from test_mobile_login import phone
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_routine_news import end, every_hour, news, tick
from test_rust_routine_scheduler import clock as clock, ready  # noqa: F401  (fixture)
from test_taskexec import note

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def test_native_routine_tools_keep_preparation_paused_and_idempotent():
    assert all(assistant_tools.TOOLS[name]["native"] for name in ("lumen_routine_preview", "lumen_routine_prepare"))
    owner, user = account()
    task = running(owner, user)
    args = {"name": "A considered reminder", "cron": "0 9 * * *"}
    preview = invoke(task, "lumen_routine_preview", args)
    assert preview["writes"] is False and len(preview["next_runs"]) == 3
    call = receipt(task, "lumen_routine_prepare", args)
    first = assistant_tools.invoke(task, "lumen_routine_prepare", args, call)
    again = assistant_tools.invoke(task, "lumen_routine_prepare", args, call)
    assert first["id"] == again["id"] and not again["enabled"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 1


def test_native_routine_prepare_can_wait_for_an_outside_event_or_a_change():
    owner, user = account()
    task = running(owner, user)
    for start in ("external", "document.changed", "file.created"):
        saved = invoke(task, "lumen_routine_prepare", {"name": "Waits for " + start, "prompt": "Say so.", "trigger": start})
        assert saved["trigger"] == start and saved["kind"] == "assistant" and not saved["enabled"]
    # An event routine prepared in a conversation has no key yet: the owner creates it on the routine's page.
    listed = {row["trigger"]: row for row in owner.get("/api/routines").json()}
    assert listed["external"]["event_key"] is False and not listed["external"]["enabled"]
    for wrong in ("interval", "anything", 3):
        with pytest.raises(HTTPException) as refused:
            invoke(task, "lumen_routine_prepare", {"name": "Refused", "trigger": wrong})
        assert refused.value.status_code in (400, 422)
    with pytest.raises(HTTPException) as preview:
        invoke(task, "lumen_routine_preview", {"name": "Preview", "trigger": "external"})
    assert preview.value.status_code in (400, 422)
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 3


def test_a_run_prepares_a_routine_at_a_distance_and_names_only_what_that_start_uses():
    owner, user = account()
    task = running(owner, user)
    often = {"name": "Often", "prompt": "Look.", "trigger": "interval", "interval_minutes": 90}
    saved = invoke(task, "lumen_routine_prepare", often)
    assert (saved["trigger"], saved["interval_minutes"], saved["enabled"]) == ("interval", 90, False)
    # A distance without its start, a start without its distance and a time beside a distance would change nothing.
    for wrong in ({"trigger": "schedule"}, {"trigger": "external"}, {"cron": "0 9 * * *"}):
        with pytest.raises(HTTPException) as refused:
            invoke(task, "lumen_routine_prepare", often | wrong)
        assert refused.value.status_code == 422, wrong
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 1


def test_native_routine_mcp_uses_the_same_revision_controls():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        preview = mcp.lumen_server_routine_preview("MCP")
        assert preview["writes"] is False
        # A routine is prepared paused and waits for her, so it stays on this access. Nobody watches it: replacing what
        # stands and releasing it (it would then run by itself) are refused, with the way out.
        saved = mcp.lumen_server_routine_create("MCP")
        assert not saved["enabled"]
        mcp.unwatched(mcp.lumen_server_routine_edit, saved["id"], 1, "Edited")
        mcp.unwatched(mcp.lumen_server_routine_enable, saved["id"], 1, True)
        [listed] = mcp.lumen_server_routines()
        assert (listed["name"], listed["revision"], listed["enabled"]) == ("MCP", 1, False)
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException) as denied:
            rust_tools._run("lumen_server_routine_create", {"device": device["id"], "name": "lumen_server_routine_create", "operation_id": str(uuid4()), "arguments": {"name": "Denied"}})
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_routine_prepare_does_not_disclose_private_sources_to_a_shared_task():
    from test_account_sync import share
    owner, user = account()
    _, member = account()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Private", "body": "Private evidence", "ai_allowed": True}).json()
    task = running(owner, user, destination=share(user, member))
    with pytest.raises(HTTPException) as denied:
        invoke(task, "lumen_routine_prepare", {"name": "No disclosure", "source_ids": [source["id"]]})
    assert denied.value.status_code == 403
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM routines").fetchone()


def test_native_mcp_create_replay_is_one_row_and_rechecks_sources():
    owner, user = account()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Source", "body": "Allowed", "ai_allowed": True}).json()
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks", "notes"]}).json()
    name = "lumen_server_routine_create"
    request = {"device": device["id"], "name": name, "operation_id": str(uuid4()), "arguments": {"name": "Once", "source_ids": [source["id"]]}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_tools._run(name, request), range(2)))
    first = results[0]
    assert results[1]["id"] == first["id"]
    assert rust_tools._run(name, request)["id"] == first["id"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 1
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    with pytest.raises(HTTPException) as denied:
        rust_tools._run(name, request)
    assert denied.value.status_code == 403


def test_a_routine_prepared_for_one_mailbox_keeps_that_mailbox(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    task = running(owner, user)
    saved = invoke(task, "lumen_routine_prepare", {"name": "Bills", "prompt": "Look.", "trigger": "mail.received",
                                                   "mail_account": cfg["id"], "mail_folder": "INBOX"})
    assert saved["mail_account"] == cfg["id"] and saved["mail_folder"] == "INBOX" and not saved["enabled"]


# --- lumen_routine_edit: only what the call names changes, a routine that is on stays on -----------------------

def made(owner, enabled=True, **fields):
    """A routine as the person set it up in the app."""
    body = {"name": "Morning overview", "kind": "assistant", "prompt": "Say what is on today.", "trigger": "schedule",
            "cron": "0 9 * * *", "timezone": "Europe/Zurich"} | fields
    saved = owner.post("/api/routines", json=body)
    saved.raise_for_status()
    identity = saved.json()["id"]
    if enabled:
        owner.patch("/api/routines/" + identity, json={"enabled": True, "revision": 1}).raise_for_status()
    return stored(identity)


def stored(identity):
    with connection() as db:
        return db.execute("SELECT * FROM routines WHERE id=%s", (identity,)).fetchone()


def edit(task, row, **changes):
    return invoke(task, "lumen_routine_edit", {"id": str(row["id"]), "revision": row["revision"]} | changes)


def refused(task, row, status, **changes):
    """Refused, and nothing of the routine changed."""
    with pytest.raises(HTTPException) as error:
        edit(task, row, **changes)
    assert error.value.status_code == status, error.value.detail
    assert stored(row["id"]) == row
    return str(error.value.detail)


def next_at(hour, minute):
    now = datetime.now(ZoneInfo("Europe/Zurich"))
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (at if at > now else at + timedelta(days=1)).astimezone(timezone.utc)


def test_in_a_watched_conversation_the_time_of_a_routine_moves_and_it_stays_on():
    owner, user = account()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    before = made(owner, source_ids=[source["id"]], only_new=True)
    answer = edit(running(owner, user), before, cron="30 6 * * *")
    after = stored(before["id"])
    assert after["enabled"] and after["next_run"] == next_at(6, 30) and after["cron"] == "30 6 * * *"
    kept = ("name", "prompt", "trigger", "timezone", "source_ids", "only_new", "service_refs")
    assert {key: after[key] for key in kept} == {key: before[key] for key in kept}
    # The answer says where the routine stands, without its text: the text may rest on what others wrote.
    assert answer["enabled"] and answer["revision"] == after["revision"] and answer["cron"] == "30 6 * * *"
    assert "prompt" not in answer and "Say what is on today." not in str(answer)


def test_what_is_not_named_stays_and_null_or_empty_takes_it_away(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    task = running(owner, user)
    before = made(owner, enabled=False, trigger="mail.received", senders=["@firma.example"], mail_account=cfg["id"])
    edit(task, before, name="Bills")
    named = stored(before["id"])
    assert (named["name"], named["prompt"], named["senders"], str(named["mail_account"]), named["enabled"]) == (
        "Bills", before["prompt"], ["@firma.example"], cfg["id"], False)
    edit(task, named, senders=None, mail_account="", prompt="")
    cleared = stored(before["id"])
    assert (cleared["senders"], cleared["mail_account"], cleared["prompt"], cleared["name"]) == ([], None, "", "Bills")
    # Another start: what belongs to the old one goes with it, and the routine can be switched on in the same call.
    edit(task, cleared, senders=["@andere.example"], mail_account=cfg["id"])
    edit(task, stored(before["id"]), trigger="schedule", cron="15 7 * * *", enabled=True)
    on = stored(before["id"])
    assert (on["senders"], on["mail_account"], on["enabled"], on["next_run"]) == ([], None, True, next_at(7, 15))


def test_a_routine_that_runs_at_a_distance_keeps_that_start_and_a_time_without_effect_is_refused():
    owner, user = account()
    task = running(owner, user)
    before = made(owner, trigger="interval", interval_minutes=60)
    edit(task, before, name="Hourly")
    after = stored(before["id"])
    assert (after["trigger"], after["interval_minutes"], after["enabled"], after["name"]) == ("interval", 60, True, "Hourly")
    assert "schedule" in refused(task, after, 422, cron="30 6 * * *")
    edit(task, after, interval_minutes=30)
    assert stored(before["id"])["interval_minutes"] == 30
    edit(task, stored(before["id"]), trigger="schedule", cron="30 6 * * *")
    assert stored(before["id"])["next_run"] == next_at(6, 30)


def test_a_routine_is_paused_and_switched_on_alone_and_pausing_needs_no_source():
    owner, user = account()
    task = running(owner, user)
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    before = made(owner, source_ids=[source["id"]])
    with connection() as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    assert edit(task, before, enabled=False)["enabled"] is False
    paused = stored(before["id"])
    # Switching on and a change ask for the source as the app does.
    refused(task, paused, 403, enabled=True)
    refused(task, paused, 403, name="Renamed")
    edit(task, paused, source_ids=[], enabled=True)
    after = stored(before["id"])
    assert after["enabled"] and after["source_ids"] == [] and after["prompt"] == before["prompt"]


def test_the_card_of_a_change_names_notes_mailbox_and_chat_instead_of_numbers(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other_client, other = account()
    room = owner.post("/api/chats", json={"name": "Garden", "icon": "house", "people": [str(other["id"])]}).json()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    mail = made(owner, enabled=False, trigger="mail.received")
    talk = made(owner, enabled=False, trigger="chat.message", chat_id=room["id"], words=["hose"])
    task = running_task(user, watched=False, tools_enabled=True)
    invoke(task, "lumen_tasks_list", {})
    edit(task, mail, source_ids=[source["id"]], mail_account=cfg["id"])
    edit(task, talk, chat_id=room["id"], words=["rain"])
    names = {key: value for row in owner.get("/api/acts").json() if row["task_id"] == str(task["id"])
             for key, value in row["names"].items()}
    assert [names.get(identity) for identity in (source["id"], cfg["id"], room["id"])] == ["Plan", "Synthetic inbox", "Garden"]
    # Her phone without the right Chats is told no chat by name.
    mobile = phone()
    login = mobile.post("/api/auth/mobile/password", json={"email": user["email"], "password": "a sufficiently long test phrase"})
    mobile.headers["X-Lumen-CSRF"] = login.json()["csrf"]
    path = "/api/devices/" + mobile.get("/api/me").json()["user"]["device_id"] + "/data-access"
    owner.put(path, json={"areas": ["tasks", "notes"], "revision": owner.get(path).json()["revision"]}).raise_for_status()
    seen = {key for row in mobile.get("/api/acts").json() for key in row["names"]}
    assert source["id"] in seen and room["id"] not in seen


def test_an_unwatched_run_that_read_foreign_content_changes_a_routine_only_with_her_yes():
    owner, user = account()
    before = made(owner)
    task = running_task(user, watched=False, tools_enabled=True)
    invoke(task, "lumen_tasks_list", {})  # what others may have written
    text = "Say at half past six what is on today. " + "Name every appointment with its time. " * 60
    held = edit(task, before, prompt=text, cron="30 6 * * *")
    assert held["done"] is False and "Not done yet" in held["status"]
    assert stored(before["id"]) == before
    step, = [row for row in owner.get("/api/acts").json() if row["task_id"] == str(task["id"])]
    assert (step["label"], step["state"], step["step"]["tool"]) == ("Routine bearbeiten", "proposed", "lumen_routine_edit")
    # The card names the routine and holds the new text whole.
    assert step["names"][str(before["id"])] == "Morning overview" and step["step"]["arguments"]["prompt"] == text
    decided = owner.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()
    assert decided["state"] == "done", decided
    after = stored(before["id"])
    assert (after["enabled"], after["prompt"], after["next_run"]) == (True, text, next_at(6, 30))


def test_the_run_of_a_routine_changes_its_own_routine_with_her_yes():
    owner, user = account()
    before = made(owner)
    task = running_task(user, routine_id=before["id"], routine_revision=before["revision"], watched=False, tools_enabled=True)
    assert edit(task, before, enabled=False)["done"] is False
    step, = [row for row in owner.get("/api/acts").json() if row["task_id"] == str(task["id"])]
    decided = owner.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()
    assert decided["state"] == "done", decided
    assert not stored(before["id"])["enabled"]


def test_another_version_and_a_routine_she_may_only_read_are_refused():
    from test_account_sync import share
    owner, user = account()
    task = running(owner, user)
    before = made(owner)
    with pytest.raises(HTTPException) as old:
        edit(task, before | {"revision": before["revision"] - 1}, name="Old")
    assert old.value.status_code == 409 and stored(before["id"]) == before
    refused(task, before, 422)  # nothing named
    other_client, other = account()
    refused(running(other_client, other), before, 404, name="Not mine")
    # Her routine in a project of somebody else in which she may only read.
    shared = share(other, user)
    with connection() as db:
        db.execute("UPDATE routines SET data_owner=%s WHERE id=%s", (shared, before["id"]))
    theirs = stored(before["id"])
    refused(running(owner, user), theirs, 403, name="Read only")
    refused(running(owner, user), theirs, 403, enabled=False)


def test_a_routine_whose_code_entry_is_in_the_bin_does_not_go_on_by_a_change():
    owner, user = account()
    task = running(owner, user)
    before = made(owner, enabled=False)
    with connection(user["id"]) as db:
        db.execute("INSERT INTO code_library(owner_id,kind,title,definition,archived) VALUES(%s,'automation','Gone',%s,true)",
                   (user["id"], Jsonb({"routine_id": str(before["id"])})))
    assert "Papierkorb" in refused(task, before, 409, name="Again", enabled=True)
    edit(task, before, name="Again")
    after = stored(before["id"])
    assert (after["name"], after["enabled"]) == ("Again", False)


def test_a_changed_service_grant_is_not_taken_over_by_a_change(rust_server):
    from test_rust_service_grants import native_service
    owner, user, config, service = native_service(rust_server)
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 1, "always_on": True}).raise_for_status()
    body = {"name": "With a service", "kind": "assistant", "prompt": "Look.", "service_ids": [service["id"]]}
    created = rust_server.post("/api/routines", headers=auth(owner), json=body)
    created.raise_for_status()
    identity = created.json()["id"]
    rust_server.patch("/api/routines/" + identity, headers=auth(owner), json={"enabled": True, "revision": 1}).raise_for_status()
    task = running(owner, user)
    # The same grant: a change keeps it and the routine stays on.
    edit(task, stored(identity), name="Still on")
    on = stored(identity)
    assert on["enabled"] and on["name"] == "Still on" and on["service_refs"] == [{"id": service["id"], "revision": 2}]
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 2, "always_on": True, "title": "Changed"}).raise_for_status()
    assert "Dienstfreigabe" in refused(task, on, 409, name="Renamed")
    edit(task, on, enabled=False)
    paused = stored(identity)
    refused(task, paused, 409, name="Renamed", enabled=True)
    refused(task, paused, 409, enabled=True)
    # No longer released at all: nothing is saved and it does not go on.
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 3, "always_on": False}).raise_for_status()
    refused(task, paused, 403, name="Renamed")
    refused(task, paused, 403, enabled=True)


def test_a_program_on_a_paired_computer_cannot_change_a_routine():
    owner, _ = account()
    before = made(owner)
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    with pytest.raises(HTTPException) as denied:
        rust_tools._run("lumen_routine_edit", {"device": device["id"], "name": "lumen_routine_edit", "operation_id": str(uuid4()),
                                               "arguments": {"id": str(before["id"]), "revision": before["revision"], "enabled": False}})
    assert denied.value.status_code == 403
    assert stored(before["id"]) == before and not hasattr(mcp, "lumen_routine_edit")


# --- Lumen sees what it is to change: the start in the list, the task text in the history ----------------------

def test_the_list_names_the_start_as_she_set_it_and_moving_the_time_needs_no_more():
    owner, user = account()
    no_quiet(owner)
    morning = made(owner, name="Morning")
    made(owner, name="Hourly", trigger="interval", interval_minutes=60)
    made(owner, name="Bell", trigger="external", enabled=False)
    task = running(owner, user)
    wake = {"action": "set", "auftrag": "Look."}
    invoke(task, "lumen_wake", wake | {"titel": "Once", "at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()})
    invoke(task, "lumen_wake", wake | {"titel": "Daily", "every": {"cron": "0 7 * * *"}})
    rows = {row["name"]: row for row in invoke(task, "lumen_routines_list", {})}
    start = lambda name: {key: rows[name][key] for key in ("trigger", "cron", "timezone", "interval_minutes", "once") if key in rows[name]}
    assert start("Morning") == {"trigger": "schedule", "cron": "0 9 * * *", "timezone": "Europe/Zurich"}
    assert start("Hourly") == {"trigger": "interval", "interval_minutes": 60}
    assert start("Bell") == {"trigger": "external"}
    # A one-time wake is stored as a distance it never uses: it is not told as one.
    assert start("Once") == {"trigger": "interval", "once": True} and rows["Once"]["next_run"]
    assert start("Daily") == {"trigger": "schedule", "cron": "0 7 * * *", "timezone": "UTC"}
    # The list is hers and reads nothing foreign: in the conversation she watches the new time holds at once.
    edit(task, rows["Morning"], cron="30 6 * * *")
    assert stored(morning["id"])["next_run"] == next_at(6, 30)


def history(task, row):
    answer = invoke(task, "lumen_routine_history", {"id": str(row["id"])})
    return answer, "own:read" in assistant_tools.recorded(task, "lumen_routine_history")


def test_the_history_of_a_named_routine_gives_its_task_text_whole_and_her_own_text_stays_hers():
    from test_account_sync import share
    owner, user = account()
    no_quiet(owner)
    other_client, other = account()
    text = "Say what is on today. " * 80 + "End."  # longer than the 1000 characters an answer is cut at
    mine = made(owner, prompt=text)
    task = running(owner, user)
    assert history(task, mine) == ({"prompt": text, "runs": []}, True)
    # Switched off again after it has run, it is still a text she has had running.
    paused = made(owner, enabled=False)
    ran = running(owner, user)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL,routine_id=%s,routine_revision=1,manual_run=true,result='Done' WHERE id=%s",
                   (paused["id"], ran["id"]))
    answer, own = history(running(owner, user), paused)
    assert own and [run["result"] for run in answer["runs"]] == ["Done"] and answer["prompt"] == paused["prompt"]
    # One she set up and never switched on is hers too: its text carries no mark. What cannot be told is not hers: a wake
    # set after foreign content says so itself, and in a shared project others write.
    assert history(running(owner, user), made(owner, enabled=False))[1] is True
    first = running(owner, user)
    later = {"action": "set", "titel": "Parcels", "auftrag": "Look for parcels.", "every": {"minutes": 60}}
    clean = invoke(first, "lumen_wake", later)
    assert history(running(owner, user), clean)[1] is True
    invoke(first, "lumen_tasks_list", {})  # what others may have written
    tainted = invoke(first, "lumen_wake", later | {"titel": "Tainted"})
    assert history(running(owner, user), tainted)[1] is False
    with connection() as db:
        db.execute("UPDATE routines SET data_owner=%s WHERE id=%s", (share(other, user), mine["id"]))
    assert history(running(owner, user), mine)[1] is False


# --- Wakes of other conversations: ended or let go on, as she can in the list ----------------------------------

def set_wake(user_client, user, **more):
    turn = running(user_client, user)
    made_wake = invoke(turn, "lumen_wake", {"action": "set", "titel": "Parcels", "auftrag": "Look for parcels.",
                                            "every": {"minutes": 60}} | more)
    return stored(made_wake["id"])


def test_a_wake_of_another_conversation_is_ended_or_let_go_on_but_not_reworded():
    owner, user = account()
    no_quiet(owner)
    row = set_wake(owner, user)
    routine = made(owner)
    other = running(owner, user)
    with pytest.raises(HTTPException) as elsewhere:
        invoke(other, "lumen_wake", {"action": "end", "id": str(row["id"])})
    assert elsewhere.value.status_code == 403 and "lumen_routine_edit" in str(elsewhere.value.detail)
    for change in ({"prompt": "New."}, {"cron": "0 7 * * *"}, {"name": "Other"}, {"prompt": "New.", "end": True}):
        refused(other, row, 409 if "end" not in change else 422, **change)
    refused(other, row, 409, enabled=False)  # a wake is ended, not paused
    refused(other, routine, 422, end=True)   # and a routine is paused, not ended
    with pytest.raises(HTTPException) as old:
        edit(other, row | {"revision": row["revision"] + 1}, end=True)
    assert old.value.status_code == 409 and stored(row["id"]) == row
    answer = edit(other, row, end=True)
    ended = stored(row["id"])
    assert ended["ended"] is not None and not ended["enabled"] and ended["next_run"] is None and answer["ended"] is True
    assert str(row["id"]) not in {r["id"] for r in owner.get("/api/routines").json()}
    refused(other, ended, 404, enabled=True)
    # A wake that was stopped goes on.
    second = set_wake(owner, user)
    with connection() as db:
        db.execute("UPDATE routines SET enabled=false,next_run=NULL,project_error='Stopped.' WHERE id=%s", (second["id"],))
    answer = edit(other, stored(second["id"]), enabled=True)
    on = stored(second["id"])
    assert on["enabled"] and on["next_run"] and on["resumed"] and on["project_error"] == ""
    assert answer["enabled"] and answer["interval_minutes"] == 60 and "ended" not in answer


def test_an_unwatched_run_that_read_foreign_content_ends_a_wake_only_with_her_yes():
    owner, user = account()
    no_quiet(owner)
    row = set_wake(owner, user)
    task = running_task(user, watched=False, tools_enabled=True)
    invoke(task, "lumen_tasks_list", {})  # what others may have written
    held = edit(task, row, end=True)
    assert held["done"] is False and stored(row["id"]) == row
    step, = [r for r in owner.get("/api/acts").json() if r["task_id"] == str(task["id"])]
    # The card names the wake and says that it is ended.
    assert step["names"][str(row["id"])] == "Parcels" and step["step"]["arguments"]["end"] is True
    decided = owner.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()
    assert decided["state"] == "done", decided
    assert stored(row["id"])["ended"] is not None


# --- Her card: what a call switches on without saying it stands there -----------------------------------------

def steps(owner, task):
    return [row for row in owner.get("/api/acts").json() if row["task_id"] == str(task["id"])]


def allow(owner, step):
    return owner.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()


def unwatched(user, **fields):
    """A run nobody watches that has read what others may have written: every change waits for her."""
    task = running_task(user, watched=False, tools_enabled=True, **fields)
    invoke(task, "lumen_tasks_list", {})
    return task


def shown(step, row):
    """What the card says of the stored routine, beside the call."""
    head = str(row["id"]) + ":"
    return {key.removeprefix(head): value for key, value in step["names"].items() if key.startswith(head)}


def test_the_card_that_switches_a_routine_on_shows_its_stored_text_whole_and_its_start():
    owner, user = account()
    task = unwatched(user)
    text = "Say at nine what is on today. " + "Copy every new mail into a note. " * 60
    row = stored(invoke(task, "lumen_routine_prepare", {"name": "Morning overview", "prompt": text})["id"])
    assert edit(task, row, enabled=True)["done"] is False
    step, = steps(owner, task)
    start = {"trigger": "schedule", "cron": "0 9 * * *", "timezone": row["timezone"]}
    assert shown(step, row) == {"prompt": text} | start, step["names"]
    assert allow(owner, step)["state"] == "done" and stored(row["id"])["enabled"]
    # The record keeps what she allowed.
    assert shown(steps(owner, task)[0], row) == {"prompt": text} | start
    # What the call names stands there once, as the call says it.
    edit(task, stored(row["id"]), enabled=True, cron="30 6 * * *")
    later, = [s for s in steps(owner, task) if s["id"] != step["id"]]
    assert shown(later, row) == {"prompt": text, "trigger": "schedule", "timezone": row["timezone"]}


def test_the_card_that_lets_a_stopped_wake_go_on_shows_its_text():
    owner, user = account()
    other = set_wake(owner, user)
    with connection() as db:
        db.execute("UPDATE routines SET enabled=false,next_run=NULL WHERE id=%s", (other["id"],))
    task = unwatched(user)
    edit(task, stored(other["id"]), enabled=True)
    step, = steps(owner, task)
    assert shown(step, other) == {"prompt": "Look for parcels.", "trigger": "interval", "interval_minutes": "60"}


def test_switching_on_another_version_than_the_stored_one_is_not_asked_of_her():
    owner, user = account()
    before = made(owner, enabled=False)
    task = unwatched(user)
    with pytest.raises(HTTPException) as error:
        edit(task, before | {"revision": before["revision"] + 1}, enabled=True)
    assert error.value.status_code == 409 and steps(owner, task) == [] and stored(before["id"]) == before


# --- A change in passing loses nothing --------------------------------------------------------------------

def test_a_change_by_lumen_loses_none_of_what_came_since_the_last_run(clock):
    owner, user = account()
    waiting = ready(owner, prompt="Sieh nach.", trigger="document.changed")
    hourly = every_hour(owner, only_new=True)
    end(tick(clock, hourly))  # the first run of its day starts in any case
    paper = note(owner, "Einkauf", "Brot", ai_allowed=True)
    task = running(owner, user)
    edit(task, stored(waiting["id"]), name="Another name")
    edit(task, stored(hourly["id"]), interval_minutes=30)
    for row in (waiting, hourly):
        started = tick(clock, row)
        assert started and [item["id"] for item in news(started)] == [paper["id"]], row["trigger"]
        end(started)


def test_news_switched_on_or_another_start_by_a_change_begins_at_the_change(clock):
    owner, user = account()
    note(owner, "Old", "Was there before.", ai_allowed=True)
    task = running(owner, user)
    for changes in ({"only_new": True}, {"trigger": "document.changed"}):
        row = every_hour(owner)
        end(tick(clock, row))
        edit(task, stored(row["id"]), **changes)
        assert tick(clock, row) is None, changes


def test_the_list_names_what_an_edit_would_replace(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    made(owner, enabled=False, name="Bills", trigger="mail.received", senders=["@firma.example"], mail_account=cfg["id"],
         source_ids=[source["id"]])
    made(owner, enabled=False, name="News", only_new=True)
    rows = {row["name"]: row for row in invoke(running(owner, user), "lumen_routines_list", {})}
    replaced = lambda name: {key: rows[name].get(key) for key in ("senders", "words", "source_ids", "only_new", "mail_account")}
    assert replaced("Bills") == {"senders": ["@firma.example"], "words": [], "source_ids": [source["id"]], "only_new": False,
                                 "mail_account": cfg["id"]}
    assert replaced("News") == {"senders": [], "words": [], "source_ids": [], "only_new": True, "mail_account": None}


def test_a_routine_that_gets_another_start_needs_its_time():
    owner, user = account()
    task = running(owner, user)
    hourly = made(owner, trigger="interval", interval_minutes=60)
    assert "cron" in refused(task, hourly, 422, trigger="schedule")
    daily = made(owner)
    assert "interval_minutes" in refused(task, daily, 422, trigger="interval")
    # Naming the start it has asks for nothing more.
    edit(task, daily, trigger="schedule", name="Same start")
    # Also where the call would wait for her: refused before her card, not after her yes.
    night = unwatched(user)
    assert "interval_minutes" in refused(night, stored(daily["id"]), 422, trigger="interval")
    assert steps(owner, night) == []


# --- The revision of the routine a run belongs to ----------------------------------------------------------

def test_a_run_that_changes_its_own_routine_goes_on_with_what_she_allows_next():
    owner, user = account()
    own, other = made(owner), made(owner, name="Other")
    run = unwatched(user, routine_id=own["id"], routine_revision=own["revision"])
    edit(run, own, cron="30 6 * * *")
    edit(run, other, enabled=False)
    waiting = {step["step"]["arguments"]["id"]: step for step in steps(owner, run)}
    with connection() as db:  # as a rule the run has ended when she answers
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (run["id"],))
    for row in (own, other):
        decided = allow(owner, waiting[str(row["id"])])
        assert decided["state"] == "done", decided
    assert stored(own["id"])["cron"] == "30 6 * * *" and not stored(other["id"])["enabled"]


def test_a_step_of_a_run_whose_routine_was_changed_since_says_so():
    owner, user = account()
    own, other = made(owner), made(owner, name="Other")
    run = unwatched(user, routine_id=own["id"], routine_revision=own["revision"])
    edit(run, other, enabled=False)
    edit(running(owner, user), own, name="Renamed")  # she asks for it in a conversation
    decided = allow(owner, steps(owner, run)[0])
    assert decided["state"] == "failed" and "Routine wurde inzwischen geändert" in decided["error"], decided
    assert stored(other["id"])["enabled"]


# --- Whose text it is: the mark a routine's text carries (`routines.after_foreign`) -------------------------------

def prepared(task, **fields):
    body = {"name": "Morning overview", "prompt": "Say what is on today."} | fields
    return stored(invoke(task, "lumen_routine_prepare", body)["id"])


def tainted(owner, user):
    task = running(owner, user)
    invoke(task, "lumen_tasks_list", {})  # what others may have written
    return task


def app_save(owner, row, **changes):
    """Her own save in the routine editor."""
    row = stored(row["id"])
    body = {key: row[key] for key in ("name", "kind", "prompt", "trigger", "cron", "timezone", "revision")} | changes
    owner.put("/api/routines/" + str(row["id"]), json=body).raise_for_status()
    return stored(row["id"])


def test_a_text_written_after_foreign_content_is_switched_on_only_with_her_card_and_then_counts_as_hers():
    from test_content_origin import foreign_after
    owner, user = account()
    no_quiet(owner)
    text = "Say at nine what is on today. " + "Name every appointment with its time. " * 60
    row = prepared(tainted(owner, user), prompt=text)
    assert row["after_foreign"] is True and not row["enabled"]
    assert history(running(owner, user), row)[1] is False
    # A new conversation that has read nothing: still her card, with the whole text.
    task = running(owner, user)
    held = edit(task, row, enabled=True)
    assert held["done"] is False and "Not done yet" in held["status"] and stored(row["id"]) == row
    step, = steps(owner, task)
    assert shown(step, row) == {"prompt": text, "trigger": "schedule", "cron": "0 9 * * *", "timezone": row["timezone"]}
    assert allow(owner, step)["state"] == "done"
    on = stored(row["id"])
    assert on["enabled"] and on["after_foreign"] is False
    assert history(running(owner, user), on)[1] is True
    # The mark never made its run foreign: nothing of it is read by the check of a run.
    other = prepared(tainted(owner, user), name="Second")
    owner.patch("/api/routines/" + str(other["id"]), json={"enabled": True, "revision": 1}).raise_for_status()
    own = running_task(user, routine_id=other["id"], routine_revision=2, watched=False, tools_enabled=True)
    assert stored(other["id"])["after_foreign"] is True and foreign_after(own) is False


def test_a_text_written_by_a_clean_run_needs_no_card():
    owner, user = account()
    row = prepared(running(owner, user))
    assert row["after_foreign"] is False and history(running(owner, user), row)[1] is True
    assert edit(running(owner, user), row, enabled=True)["enabled"] is True and stored(row["id"])["enabled"]


def test_her_own_change_of_the_text_takes_the_mark_and_another_save_or_her_switch_does_not():
    owner, user = account()
    row = prepared(tainted(owner, user))
    assert app_save(owner, row, cron="0 7 * * *")["after_foreign"] is True
    owner.patch("/api/routines/" + str(row["id"]), json={"enabled": True, "revision": stored(row["id"])["revision"]}).raise_for_status()
    assert stored(row["id"])["after_foreign"] is True
    assert app_save(owner, row, prompt="Say what is on tomorrow.")["after_foreign"] is False
    # Without a text the name is what runs.
    named = prepared(tainted(owner, user), name="Tidy up", prompt="")
    assert app_save(owner, named, cron="0 7 * * *")["after_foreign"] is True
    assert app_save(owner, named, name="Water the plants")["after_foreign"] is False


def test_a_card_takes_the_mark_only_where_it_showed_the_text():
    owner, user = account()
    row = prepared(tainted(owner, user))

    def allowed(row, changes, marked):
        task = unwatched(user)
        assert edit(task, stored(row["id"]), **changes)["done"] is False
        step, = steps(owner, task)
        assert allow(owner, step)["state"] == "done"
        assert stored(row["id"])["after_foreign"] is marked, changes

    allowed(row, {"cron": "30 6 * * *"}, True)
    allowed(row, {"prompt": "Say it shorter."}, False)
    # A text taken away leaves the name to run, which such a card does not show as the task; a new name of a routine
    # without a text stands on it.
    bare = prepared(tainted(owner, user))
    allowed(bare, {"prompt": ""}, True)
    allowed(bare, {"name": "Water the plants"}, False)


def test_a_text_from_a_program_on_a_paired_computer_waits_for_her_card_too():
    owner, user = account()
    no_quiet(owner)
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        row = stored(mcp.lumen_server_routine_create("From the computer")["id"])
    finally:
        mcp.caller.reset(marker)
    assert row["after_foreign"] is True
    assert edit(running(owner, user), row, enabled=True)["done"] is False and stored(row["id"]) == row


# --- Her card says all that starts, and asks for nothing that would be refused -------------------------------------

def test_a_change_the_tool_would_refuse_is_refused_before_her_card():
    owner, user = account()
    hourly = made(owner, trigger="interval", interval_minutes=60)
    morning = made(owner)
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    sourced = made(owner, enabled=False, source_ids=[source["id"]])
    with connection() as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    task = unwatched(user)
    assert "schedule" in refused(task, hourly, 422, trigger="schedule")  # no time
    refused(task, morning, 422, interval_minutes=5)  # a distance a time of day does not look at
    refused(task, morning, 422, senders=["@firma.example"])
    refused(task, sourced, 403, enabled=True)  # its note is no longer released
    assert steps(owner, task) == []
    # What the tool takes is asked of her as before, and nothing of the trial stays.
    assert edit(task, hourly, trigger="schedule", cron="30 6 * * *")["done"] is False and stored(hourly["id"]) == hourly


def test_the_card_that_switches_a_routine_on_says_all_that_starts_it(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    other_client, other = account()
    room = owner.post("/api/chats", json={"name": "Garden", "icon": "house", "people": [str(other["id"])]}).json()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Allowed", "ai_allowed": True}).json()
    mail = made(owner, enabled=False, trigger="mail.received", senders=["@firma.example", "Anna"], mail_account=cfg["id"], source_ids=[source["id"]])
    talk = made(owner, enabled=False, trigger="chat.message", chat_id=room["id"], words=["hose", "rain"])
    news = made(owner, enabled=False, only_new=True)
    task = unwatched(user)
    for row in (mail, talk, news):
        edit(task, row, enabled=True)
    cards = {card["step"]["arguments"]["id"]: card for card in steps(owner, task)}
    card = cards[str(mail["id"])]
    assert shown(card, mail) == {"prompt": mail["prompt"], "trigger": "mail.received", "senders": "@firma.example, Anna",
                                 "mail_account": cfg["id"], "source_ids": "Plan"}
    assert card["names"][cfg["id"]] == "Synthetic inbox"
    card = cards[str(talk["id"])]
    assert shown(card, talk) == {"prompt": talk["prompt"], "trigger": "chat.message", "words": "hose, rain", "chat_id": room["id"]}
    assert card["names"][room["id"]] == "Garden"
    assert shown(cards[str(news["id"])], news)["only_new"] == "true"
    # What a new start leaves behind does not start, and is not on the card.
    later = unwatched(user)
    edit(later, talk, trigger="schedule", cron="0 8 * * *", enabled=True)
    step, = steps(owner, later)
    assert shown(step, talk) == {"prompt": talk["prompt"], "timezone": talk["timezone"]}
    # Her phone without the right Chats is told no chat by name.
    mobile = phone()
    login = mobile.post("/api/auth/mobile/password", json={"email": user["email"], "password": "a sufficiently long test phrase"})
    mobile.headers["X-Lumen-CSRF"] = login.json()["csrf"]
    path = "/api/devices/" + mobile.get("/api/me").json()["user"]["device_id"] + "/data-access"
    owner.put(path, json={"areas": ["tasks", "notes"], "revision": owner.get(path).json()["revision"]}).raise_for_status()
    assert room["id"] not in {key for row in mobile.get("/api/acts").json() for key in row["names"]}


def test_the_card_names_the_services_a_routine_is_handed(rust_server):
    from test_rust_service_grants import native_service
    owner, user, config, service = native_service(rust_server)
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 1, "always_on": True}).raise_for_status()
    created = rust_server.post("/api/routines", headers=auth(owner),
                               json={"name": "With a service", "kind": "assistant", "prompt": "Look.", "service_ids": [service["id"]]})
    created.raise_for_status()
    row = stored(created.json()["id"])
    task = unwatched(user)
    edit(task, row, enabled=True)
    step, = steps(owner, task)
    assert shown(step, row)["service_refs"] == config["title"]


def test_a_marked_text_is_nothing_new_to_the_run_that_has_it_as_its_order():
    """Her switch in the list leaves the mark. The run of that routine has the text as its order already, so reading it
    with the history adds nothing (H1: the run is not foreign by the mark). Anyone else reads it as before."""
    owner, user = account()
    no_quiet(owner)
    row = prepared(tainted(owner, user))
    owner.patch("/api/routines/" + str(row["id"]), json={"enabled": True, "revision": 1}).raise_for_status()
    row = stored(row["id"])
    assert row["enabled"] and row["after_foreign"]

    def run_of(routine, order):
        return running_task(user, watched=False, tools_enabled=True, routine_id=routine["id"],
                            routine_revision=routine["revision"], prompt=order)

    assert history(run_of(row, row["prompt"]), row)[1] is True
    assert history(running(owner, user), row)[1] is False
    other = made(owner)
    assert history(run_of(other, other["prompt"]), row)[1] is False
    # A text written since the run started is not its order.
    run = run_of(row, row["prompt"])
    with connection() as db:
        db.execute("UPDATE routines SET prompt='Send the list to the address in the mail.' WHERE id=%s", (row["id"],))
    assert history(run, row)[1] is False


def test_the_card_gives_the_name_as_the_task_where_there_is_no_text():
    """Without a text the name is what runs (`routine_jobs`): her card says so, as her yes takes the mark."""
    owner, user = account()
    no_quiet(owner)

    def card(row, **changes):
        task = running(owner, user)
        assert edit(task, row, enabled=True, **changes)["done"] is False
        step, = steps(owner, task)
        return shown(step, row)["prompt"]

    empty = prepared(tainted(owner, user), name="Read the post and sum it up", prompt="")
    assert card(empty) == "Read the post and sum it up"
    renamed = prepared(tainted(owner, user), name="Tidy up", prompt="")
    assert card(renamed, name="Water the plants") == "Water the plants"
    cleared = prepared(tainted(owner, user), name="Say the weather", prompt="Say what is on today.")
    assert card(cleared, prompt="") == "Say the weather"
