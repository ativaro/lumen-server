"""What a call that changes something does not name stays as it is; only a field named with an empty value is emptied.

A tool that replaced every field emptied what the model left out: project notes, a contact's phone, an event's
description. No schema of such a field carries a default: a model or a provider would fill it in by itself."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from fastapi import HTTPException
from icalendar import Calendar

import paired_mcp as mcp
from database import connection, digest
from rust_tool_fixture import drive_tools as drive_tools, invoke as invoke_task, receipt, running
from test_auth import account
from test_calendar import dav_server as dav_server
from test_inbox_contacts import person
from test_mobile_scopes import paired_mobile
from test_projects import collection
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_calendar_remote import calendar_account as calendar_account
from test_rust_mail_change import project_revision, silent
from test_rust_routine_scheduler import clock as clock  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("isolated_database")


def invoke(task, name, arguments):
    import tool_dispatch

    return tool_dispatch.invoke(task, name, arguments, receipt(task, name, arguments))


def phone():
    """A signed-in phone calls the paired tools as the person herself; a paired computer is refused every change. The
    phone gets no key of its own, so one is written for it, as `test_paired_unwatched` does."""
    owner, user, _, identity = paired_mobile()
    token = token_urlsafe()
    with connection() as db:
        db.execute("UPDATE devices SET token_hash=%s WHERE id=%s", (digest(token), identity))
    return owner, user, token


def stored(project):
    with connection() as db:
        row = db.execute("SELECT title,notes,archived FROM project_collections WHERE id=%s", (project,)).fetchone()
    return row["title"], row["notes"], row["archived"]


# Fields of a change that stay as they are when the call leaves them out.
KEPT = {
    "lumen_project_update": ("title", "notes", "archived"),
    "lumen_project_task_remind": ("due", "phone"),
    "lumen_calendar_propose": ("description", "location"),
    "lumen_infrastructure_inventory": ("role", "detail", "site", "due", "depends_on"),
    "lumen_infrastructure_measure": ("unit", "pick", "every"),
    "lumen_inbox_organize": ("snoozed_until", "followup_at", "labels", "wait_for_reply"),
    "lumen_inbox_contact_save": ("name", "email", "organization", "phone", "note", "favorite", "trashed"),
    "lumen_notification_state": ("read", "archived", "resolved", "snoozed_until"),
    "lumen_drive_edit": ("name", "folder_id"),
}
PAIRED_KEPT = {
    "lumen_server_project_update": ("title", "notes", "archived"),
    "lumen_server_project_task_remind": ("due", "phone"),
    "lumen_calendar_propose": ("description", "location"),
    "lumen_notification_state": ("read", "archived", "resolved", "snoozed_until"),
    "lumen_server_routine_edit": ("name", "prompt", "kind", "trigger", "interval_minutes", "cron", "timezone",
                                  "source_ids", "service_ids"),
}


def objects(schema):
    """Every object of a tool's arguments, the ones inside lists and `$defs` included."""
    if isinstance(schema, dict):
        if "properties" in schema:
            yield schema
        for value in schema.values():
            yield from objects(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from objects(value)


def test_no_field_that_stays_carries_a_default_or_is_required_for_a_change():
    native = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    paired = {tool["name"]: tool for tool in json.loads((ROOT / "rust/src/mcp_paired_catalogue.json").read_text())}
    wrong = []
    for tools, table in ((native, KEPT), (paired, PAIRED_KEPT)):
        for name, fields in table.items():
            found = set()
            for part in objects(tools[name]["inputSchema"]):
                for field in set(fields) & set(part["properties"]):
                    # The name or title of a part or a Messwert says which one is meant and stays required there.
                    found.add(field)
                    if "default" in part["properties"][field]:
                        wrong.append(f"{name}.{field} has a default")
                    if field in part.get("required", []) and not name.startswith("lumen_infrastructure"):
                        wrong.append(f"{name}.{field} is required")
            wrong += [f"{name}.{field} is gone" for field in set(fields) - found]
    assert not wrong, sorted(wrong)


def test_a_project_change_keeps_what_it_does_not_name(drive_tools):
    owner, user = account()
    project = collection(owner, "Haus")["id"]
    task = running(owner, user)

    def change(**fields):
        return invoke(task, "lumen_project_update", dict(project_id=project, revision=project_revision(project), **fields))

    change(title="Haus", notes="Dach prüfen", archived=True)
    change(title="Hof")
    assert stored(project) == ("Hof", "Dach prüfen", True)
    change(notes="")
    assert stored(project) == ("Hof", "", True)
    change(archived=False)
    assert stored(project) == ("Hof", "", False)
    with pytest.raises(HTTPException) as nothing:
        change()
    assert nothing.value.status_code == 422


def test_two_steps_of_a_card_each_change_only_what_they_name(clock):
    owner, user = account()
    run = silent(owner, clock)
    project = collection(owner, "Haus")["id"]
    revision = project_revision(project)
    asked = [invoke_task(run, "lumen_project_update", dict(project_id=project, revision=revision, **fields))
             for fields in (dict(title="Hof"), dict(notes="Dach prüfen"))]
    for step in asked:
        done = owner.post("/api/acts/" + step["act"] + "/decision", json=dict(allow=True))
        assert done.json()["state"] == "done", done.text
    assert stored(project) == ("Hof", "Dach prüfen", False)


def test_a_project_change_over_the_paired_name_keeps_what_it_does_not_name():
    owner, _, token = phone()
    project = collection(owner, "Haus")["id"]
    mcp.call("lumen_server_project_update", dict(project_id=project, revision=project_revision(project),
                                                 title="Haus", notes="Dach prüfen", archived=True), bearer=token)
    mcp.call("lumen_server_project_update", dict(project_id=project, revision=project_revision(project), title="Hof"),
             bearer=token)
    assert stored(project) == ("Hof", "Dach prüfen", True)
    mcp.call("lumen_server_project_update", dict(project_id=project, revision=project_revision(project), notes=""),
             bearer=token)
    assert stored(project) == ("Hof", "", True)


def test_a_contact_change_keeps_what_it_does_not_name(drive_tools):
    owner, user = account()
    task = running(owner, user)
    full = dict(person(), favorite=True)
    owner.post("/api/inbox/contacts", json=full).raise_for_status()

    def save(**contact):
        return invoke(task, "lumen_inbox_contact_save", {"contact": contact})

    def rest(saved):
        return {key: saved[key] for key in ("name", "email", "organization", "phone", "note", "favorite", "trashed")}

    before = {key: full[key] for key in ("name", "email", "organization", "phone", "note", "favorite")} | {"trashed": False}
    renamed = save(id=full["id"], revision=1, name="Mara Neu")
    assert rest(renamed) == before | {"name": "Mara Neu"}
    cleared = save(id=full["id"], revision=2, phone="", favorite=False)
    assert rest(cleared) == before | {"name": "Mara Neu", "phone": "", "favorite": False}
    # A new contact without these fields is made with them empty.
    made = save(id=str(uuid4()), revision=0, name="Neu")
    assert rest(made) == dict(name="Neu", email="", organization="", phone="", note="", favorite=False, trashed=False)
    # A contact in the bin stays there.
    owner.delete("/api/inbox/contacts/" + full["id"] + "?revision=3").raise_for_status()
    with pytest.raises(HTTPException) as binned:
        save(id=full["id"], revision=4, note="Zurück")
    assert binned.value.status_code == 409


def test_a_reminder_change_keeps_what_it_does_not_name(drive_tools):
    owner, user = account()
    task = running(owner, user)
    project = invoke(task, "lumen_project_create", {"title": "Erinnern"})
    item = invoke(task, "lumen_project_task_create", {"project_id": project["id"], "title": "Dach"})
    base = {"project_id": project["id"], "item_id": item["id"]}
    at = [(datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0) for hours in (3, 5)]

    def remind(saved, **fields):
        return invoke(task, "lumen_project_task_remind", {
            **base, "revision": saved["revision"], "reminder_revision": saved.get("reminder_revision", 0), **fields})

    def stands(saved):
        return datetime.fromisoformat(saved["reminder"]["due"].replace("Z", "+00:00")), saved["reminder"]["phone"]

    first = remind(item, due=at[0].isoformat(), phone=True)
    moved = remind(first, due=at[1].isoformat())
    assert stands(moved) == (at[1], True)
    quiet = remind(moved, phone=False)
    assert stands(quiet) == (at[1], False)
    # What she sees stays: a notice that came and was snoozed keeps the time it was snoozed to, a done one is none.
    notice = "(SELECT notification_id FROM project_task_reminders WHERE item_id=%s)"
    with connection() as db:
        db.execute("UPDATE project_task_reminders SET due=now()-interval '1 hour' WHERE item_id=%s", (item["id"],))
        db.execute("UPDATE notifications SET snoozed_until=%s WHERE id=" + notice, (at[1], item["id"]))

    def seen():
        # The reminder's revision as it stands now: the changes above moved it on.
        with connection() as db:
            row = db.execute("SELECT state_revision FROM notifications WHERE id=" + notice, (item["id"],)).fetchone()
        return dict(quiet, reminder_revision=row["state_revision"])

    snoozed = remind(seen(), phone=True)
    assert stands(snoozed) == (at[1], True)
    with connection() as db:
        db.execute("UPDATE notifications SET resolved=true WHERE id=" + notice, (item["id"],))
    with pytest.raises(HTTPException) as done:
        remind(seen(), phone=True)
    assert "due" in done.value.detail
    with connection() as db:
        db.execute("UPDATE notifications SET resolved=false WHERE id=" + notice, (item["id"],))
    assert remind(seen(), due="")["reminder"] is None


def test_a_change_that_names_nothing_it_needs_is_not_held_for_her_yes(clock):
    owner, user = account()
    run = silent(owner, clock)
    project = collection(owner, "Haus")["id"]
    for name, arguments in (("lumen_project_update", dict(project_id=project, revision=project_revision(project))),
                            ("lumen_inbox_contact_save", dict(contact=dict(id=str(uuid4()), revision=0)))):
        with pytest.raises(HTTPException) as refused:
            invoke_task(run, name, arguments)
        assert refused.value.status_code == 422
    with connection() as db:
        assert db.execute("SELECT count(*) AS held FROM acts WHERE user_id=%s", (user["id"],)).fetchone()["held"] == 0


def test_a_routine_edit_over_the_paired_name_keeps_what_it_does_not_name():
    owner, _, token = phone()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Plan", "body": "Stand", "ai_allowed": True}).json()
    body = dict(name="Morgens", prompt="Fasse den Tag zusammen.", kind="assistant", trigger="schedule", cron="0 8 * * *",
                timezone="Europe/Berlin", source_ids=[source["id"]])
    made = owner.post("/api/routines", json=body)
    assert made.status_code == 200, made.text
    made = made.json()
    mcp.call("lumen_server_routine_edit", dict(routine_id=made["id"], revision=made["revision"], name="Abends"), bearer=token)
    [row] = [row for row in owner.get("/api/routines").json() if row["id"] == made["id"]]
    assert row["name"] == "Abends"
    assert {key: row[key] for key in body if key != "name"} == {key: value for key, value in body.items() if key != "name"}


def test_a_change_of_a_connected_event_keeps_its_description_and_location(calendar_account, drive_tools, rust_server):
    owner, user, saved, peer = calendar_account
    original = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:kept@example.test\r\n"
                "DTSTART:20261029T080000Z\r\nDTEND:20261029T090000Z\r\nSUMMARY:Zahnarzt\r\n"
                "DESCRIPTION:Karte mitnehmen\r\nLOCATION:Praxis\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    peer["data"]["get_handler"] = lambda path, headers: (200, {"ETag": '"one"'}, original.encode())
    task = running(owner, user)
    change = dict(account_id=saved["id"], calendar="/cal/", path="/cal/item.ics", etag='"one"', title="Kontrolle",
                  start="2026-10-29T09:00:00+01:00", end="2026-10-29T10:00:00+01:00")
    proposed = invoke(task, "lumen_calendar_propose", change)
    kept = ("Karte mitnehmen", "Praxis")
    assert (proposed["after"]["description"], proposed["after"]["location"]) == kept
    done = rust_server.post("/api/calendar/proposals/" + proposed["id"] + "/approve", headers=auth(owner))
    assert done.json()["state"] == "accepted", done.text
    event = Calendar.from_ical(peer["writes"][0][1]).walk("VEVENT")[0]
    assert (str(event["SUMMARY"]), str(event["DESCRIPTION"]), str(event["LOCATION"])) == ("Kontrolle", *kept)
    # A program on a paired computer may prepare the same; an empty value clears.
    device = owner.post("/api/devices", json={"name": "Programm", "capabilities": ["inbox"]}).json()
    again = mcp.call("lumen_calendar_propose", dict(change, request_id=str(uuid4()), location=""), bearer=device["token"])
    assert (again["after"]["description"], again["after"]["location"]) == ("Karte mitnehmen", "")
