"""Seitentür (02.12.2026): a tool call through the paired MCP access outside a task is nobody's to watch.

The device token can be held by every program on the person's computer (the local model loop, any MCP client), so a
call through it is no more hers than a routine's run: `acts::offered` judges it by the one rule of every run nobody
watches. Reading stays, a preparation stays while its area is more than „nur lesen“, what changes at once is refused
with the way out. A phone (`Device::Mobile`) is her own sign-in and stays watched (`access::Database::reader_tool`).
"""
from uuid import uuid4

from fastapi import HTTPException
import pytest

import native_worker
from database import connection
from paired_mcp import call, token_user
from test_auth import account
from test_tool_rights import levels, names

CAPABILITIES = ["tasks", "projects", "notifications", "inbox", "household", "artifacts"]
WAY = ("Gerätezugang", "niemand zu", "Nichts wurde geändert", "Gespräch auf dem Lumen Server", "lumen_server_submit", "Serverauftrag", "lumen_act")
ROUTINE = dict(name="Morgens", prompt="Fasse den Tag zusammen.", kind="assistant", trigger="schedule", cron="0 8 * * *", timezone="Europe/Berlin")


def device(owner):
    made = owner.post("/api/devices", json={"name": "Programm", "capabilities": CAPABILITIES})
    assert made.status_code == 200, made.text
    return made.json()


def refused(token, name, arguments):
    with pytest.raises(HTTPException) as error:
        call(name, arguments, bearer=token)
    return error.value.status_code, error.value.detail


def projects(owner):
    return owner.get("/api/project-collections").json()["items"]


# What each tool that changes at once is called with; the refusal comes before the tool looks at what it is given.
CHANGING = {
    "lumen_server_project_create": lambda: dict(title="Heute", idempotency_key=str(uuid4())),
    "lumen_notification_remind": lambda: dict(title="Anrufen", due="2027-01-01T09:00:00+01:00", idempotency_key=str(uuid4())),
    "lumen_household_save": lambda: dict(entry=dict(id=str(uuid4()), title="Vertrag")),
    "lumen_inbox_organize": lambda: dict(message_id=str(uuid4()), changes=dict(favorite=True)),
    "lumen_server_routine_enable": lambda: dict(routine_id=str(uuid4()), revision=1, enabled=True),
    "lumen_server_routine_edit": lambda: dict(routine_id=str(uuid4()), revision=1, **ROUTINE),
    "lumen_server_code_start": lambda: dict(entry_id=str(uuid4()), revision=1, request_id=str(uuid4())),
    "lumen_speak": lambda: dict(request_id=str(uuid4()), text="Guten Morgen", language="de"),
}


@pytest.mark.parametrize("name", sorted(CHANGING))
def test_what_changes_at_once_is_refused_with_the_way_out_and_nothing_changes(name):
    owner, _ = account()
    paired = device(owner)
    status, text = refused(paired["token"], name, CHANGING[name]())
    assert status == 403 and all(word in text for word in WAY), text
    assert projects(owner) == []


def test_reading_stays_and_a_preparation_waits_for_her_yes_while_its_area_allows(isolated_database):
    owner, _ = account()
    paired = device(owner)
    token = paired["token"]
    assert call("lumen_server_projects", {}, bearer=token)["items"] == []
    assert call("lumen_notifications_list", {}, bearer=token) is not None
    # A routine is prepared paused: it only runs after she releases it, and releasing it is refused here.
    prepared = call("lumen_server_routine_create", dict(ROUTINE), bearer=token)
    assert prepared["enabled"] is False
    status, text = refused(token, "lumen_server_routine_enable", dict(routine_id=prepared["id"], revision=prepared["revision"], enabled=True))
    assert status == 403 and "Gerätezugang" in text
    assert call("lumen_server_routines", {}, bearer=token)[0]["enabled"] is False
    # Her area at „nur lesen“ closes the preparation as it does for a run nobody watches.
    levels(owner, tasks="read")
    status, text = refused(token, "lumen_server_routine_create", dict(ROUTINE, name="Abends"))
    assert status == 403 and "nur lesen" in text
    assert [row["name"] for row in call("lumen_server_routines", {}, bearer=token)] == ["Morgens"]


def test_a_proposal_for_a_note_waits_for_her_yes_while_notes_are_not_at_nur_lesen(isolated_database):
    owner, _ = account()
    token = device(owner)["token"]
    handed = call("lumen_server_submit", dict(prompt="Merke dir die Lieblingsfarbe.", idempotency_key=str(uuid4())), bearer=token)
    change = dict(task_id=handed["id"], title="Lieblingsfarbe", body="Blau")
    assert call("lumen_server_propose_change", change, bearer=token)["task_id"] == handed["id"]
    levels(owner, notes="read")
    status, text = refused(token, "lumen_server_propose_change", dict(change, title="Zweite"))
    assert status == 403 and "nur lesen" in text


def test_a_notice_from_a_program_is_spoken_on_its_own(isolated_database):
    owner, _ = account()
    token = device(owner)["token"]
    sent = call("lumen_notification_send", dict(kind="suggestion", title="Hinweis", body="Vom Programm", idempotency_key=str(uuid4())), bearer=token)
    with connection() as db:
        assert db.execute("SELECT proactive FROM notifications WHERE id=%s", (sent["id"],)).fetchone()["proactive"] is True


def test_a_phone_with_a_live_session_stays_hers(isolated_database):
    from accounts import new_session

    owner, user = account()
    paired = device(owner)
    with connection() as db:
        db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (paired["id"],))
        _, csrf = new_session(db, user["id"])
        db.execute("UPDATE sessions SET device_id=%s WHERE csrf=%s", (paired["id"], csrf))
    made = call("lumen_server_project_create", dict(title="Vom Handy", idempotency_key=str(uuid4())), bearer=paired["token"])
    assert made["title"] == "Vom Handy" and [p["title"] for p in projects(owner)] == ["Vom Handy"]


def test_a_conversation_she_watches_is_offered_the_tools_that_change_as_before(isolated_database):
    """The browser (and the phone's and the desktop's conversation with her key) has no tool call outside a task: its
    changes are those of a run she watches, which `acts::offered` leaves alone."""
    _, user = account()
    assert {"lumen_project_create", "lumen_notification_remind", "lumen_inbox_organize"} <= names(native_worker.running_task(user))
    assert not {"lumen_project_create", "lumen_notification_remind", "lumen_inbox_organize"} & names(native_worker.running_task(user, watched=False))


def test_a_program_hands_the_request_to_the_server_as_a_task_nobody_watches(isolated_database, rust_server):
    from test_desktop_seat import pair, task
    from test_mcp_native_tasks import client as mcp_client, rpc

    owner, _ = account()
    desktop = pair(owner)
    with mcp_client(desktop) as native:
        submitted = rpc(native, "lumen_server_submit", {"prompt": "Lege das Projekt Heute an.", "idempotency_key": str(uuid4())})
    row = task(submitted["id"])
    assert row["watched"] is False
