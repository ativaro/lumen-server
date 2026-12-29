"""Side door (02.12.2026): a tool call through the paired MCP access outside a task is nobody's to watch.

The device token can be held by every program on the person's computer (the local model loop, any MCP client), so a
call through it is no more hers than a routine's run: `acts::offered` judges it by the one rule of every run nobody
watches. Reading stays, a preparation stays while its area is more than „nur lesen“, what changes at once is refused
with the way out. A phone (`Device::Mobile`) is her own sign-in and stays watched (`access::Database::reader_tool`).
"""
from pathlib import Path
from uuid import uuid4
import json

from fastapi import HTTPException
import pytest

import native_worker
from database import connection
from paired_mcp import call, token_user
from test_auth import account
from test_tool_rights import levels, names

CAPABILITIES = ["tasks", "projects", "notifications", "inbox", "household", "artifacts"]
WAY = ("Gerätezugang", "niemand zu", "Nichts wurde geändert", "Gespräch auf dem Lumen Server", "lumen_server_submit", "Serverauftrag", "Stufe ihres Bereichs")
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


# Test every directly refused change on the endpoint. The expected results come from the reviewed
# public table, independently of the contract the implementation uses to decide.
ROOT = Path(__file__).resolve().parents[1]
CHANGING = [line.split("`")[1] for line in (ROOT / "docs/acts.md").read_text().splitlines()
            if line.startswith("| `lumen_") and "| refused, server task possible |" in line]


def change_arguments(name):
    from paired_mcp import CATALOGUE

    schema = CATALOGUE[name]["inputSchema"]
    values = {}
    for key in schema["required"]:
        kind = schema["properties"][key].get("type")
        if key.endswith("_id") or key.endswith("_key"):
            values[key] = str(uuid4())
        elif key in {"entry", "contact", "changes"}:
            values[key] = {"title": "Prüfung"}
        elif key == "change":
            values[key] = {"event": {"id": str(uuid4()), "revision": 1}}
        elif kind == "boolean":
            values[key] = True
        elif kind == "integer":
            values[key] = 1
        else:
            values[key] = {"kind": "note", "mode": "dialog", "action": "stop", "due": "2027-01-01T09:00:00Z",
                           "language": "de"}.get(key, "Prüfung")
    return values


@pytest.mark.parametrize("name", CHANGING)
def test_what_changes_at_once_is_refused_with_the_way_out_and_nothing_changes(name):
    owner, _ = account()
    paired = device(owner)
    status, text = refused(paired["token"], name, change_arguments(name))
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


def test_paired_computer_and_signed_in_mobile_reader_have_distinct_authority(isolated_database):
    from database import digest
    from secrets import token_urlsafe
    from test_mobile_scopes import paired_mobile

    owner, _, mobile, identity = paired_mobile()
    desktop = device(owner)
    with connection() as db:
        row = db.execute("SELECT kind,token_hash FROM devices WHERE id=%s", (identity,)).fetchone()
        assert row == {"kind": "mobile", "token_hash": "mobile-session:" + identity}
    # The public pairing flow issued a session cookie only. Use a synthetic credential to exercise
    # the internal mobile reader boundary without pretending the mobile app receives an MCP bearer.
    token = token_urlsafe()
    with connection() as db:
        db.execute("UPDATE devices SET token_hash=%s WHERE id=%s", (digest(token), identity))
    made = call("lumen_server_project_create", dict(title="Vom Handy", idempotency_key=str(uuid4())), bearer=token)
    assert made["title"] == "Vom Handy"
    assert refused(desktop["token"], "lumen_server_project_create", change_arguments("lumen_server_project_create"))[0] == 403
    assert [p["title"] for p in projects(owner)] == ["Vom Handy"]
    # The handset submits tasks in the signed-in app. The paired task bridge grants a native
    # computer's access. A proposal arriving there must pass that grant before reaching the note gate.
    response = mobile.post("/api/tasks", json={"prompt": "Prüfauftrag", "kind": "assistant",
                                               "idempotency_key": str(uuid4())})
    response.raise_for_status()
    task = response.json()
    change = dict(task_id=task["id"], title="Lieblingsfarbe", body="Blau")
    assert refused(token, "lumen_server_propose_change", change)[0] == 403
    with connection() as db:
        assert not db.execute("SELECT 1 FROM proposals WHERE task_id=%s", (task["id"],)).fetchone()
    assert mobile.get("/api/me").status_code == 200
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (identity,))
    assert refused(token, "lumen_server_status", {})[0] == 401


def test_a_conversation_she_watches_is_offered_the_tools_that_change_as_before(isolated_database):
    """The browser (and the phone's and the desktop's conversation with her key) has no tool call outside a task: its
    changes are those of a run she watches, which `acts::offered` leaves alone."""
    owner, user = account()
    changing = {"lumen_project_create", "lumen_notification_remind", "lumen_inbox_organize"}
    assert changing <= names(native_worker.running_task(user))
    # A run nobody watches is offered them at the level of their area: „mit Erlaubnis ändern“ (the start) holds each for her yes,
    # „nur lesen“ takes them away.
    assert changing <= names(native_worker.running_task(user, watched=False))
    levels(owner, tasks="read", mail="read")
    assert not changing & names(native_worker.running_task(user, watched=False))
    assert changing <= names(native_worker.running_task(user))


def test_a_program_hands_the_request_to_the_server_as_a_task_nobody_watches(isolated_database, rust_server):
    from test_desktop_seat import pair, task
    from test_mcp_native_tasks import client as mcp_client, rpc

    owner, _ = account()
    desktop = pair(owner)
    with mcp_client(desktop) as native:
        submitted = rpc(native, "lumen_server_submit", {"prompt": "Lege das Projekt Heute an.", "idempotency_key": str(uuid4())})
    row = task(submitted["id"])
    assert row["watched"] is False


def test_every_paired_dispatch_entry_has_a_reviewed_effect_and_route():
    """Check the complete public catalogue against the documented contract name and the actual dispatch arm.
    This is an audit of routing; the database/HTTP tests exercise the resulting authority separately."""
    import re

    root = Path(__file__).resolve().parents[1]
    public = [row["name"] for row in json.loads((root / "rust/src/mcp_paired_catalogue.json").read_text())]
    contracts = json.loads((root / "server/tool_contract.json").read_text())["tools"]
    doc = (root / "docs/acts.md").read_text().split("| MCP name |", 1)[1].split("\n\n", 1)[0]
    rows = [line.strip("|").split(" | ") for line in doc.splitlines() if line.startswith("| `lumen_")]
    table = {name.strip(" `"): (effect, route) for name, effect, route, _, _ in rows}
    source = (root / "rust/src/mcp_paired.rs").read_text().split("async fn dispatch(", 1)[1]
    source = source.split("    match name {", 1)[1].split("        _ => Err(ApiError(StatusCode::NOT_FOUND", 1)[0]
    arms = list(re.finditer(r'^        ("lumen_\w+"(?:\s*\|\s*"lumen_\w+")*) =>', source, re.M))
    bodies = {name: source[arm.end():end] for arm, end in zip(arms, [a.start() for a in arms[1:]] + [len(source)])
              for name in re.findall(r'"(lumen_\w+)"', arm[1])}
    assert len(public) == len(set(public)) == len(rows)
    assert set(public) == table.keys() == bodies.keys()

    # These operations authenticate at the account/bridge/domain boundary. An addition needs a reviewed
    # classification and a specific implementation anchor. Entries outside this group use a tool contract.
    direct = {
        "lumen_server_status": ("reads", "caller.status.clone()"),
        "lumen_server_sync": ("reads", "devices_bridge::sync_snapshot("),
        "lumen_server_task": ("reads", "paired_task(caller, db, method"),
        "lumen_server_cancel": ("changes", "paired_task(caller, db, method"),
        "lumen_server_complete": ("changes", 'paired_task(caller, db, "complete"'),
        "lumen_server_submit": ("creates a task", 'paired_task(caller, db, "submit"'),
        "lumen_server_open_artifact": ("acts on the device", 'paired_task(caller, db, "open_artifact"'),
        "lumen_inbox_accounts": ("reads", "inbox_metadata::account_values("),
        "lumen_inbox_labels": ("reads", "inbox_messages::labels_in("),
        "lumen_inbox_thread": ("reads", "inbox_messages::thread_in("),
        "lumen_inbox_folders": ("reads", "Read::Folders"),
        "lumen_inbox_messages": ("reads", "Read::Headers("),
        "lumen_inbox_message": ("reads", "Read::Message("),
        "lumen_server_tools": ("reads", "assistant_catalogue::device_rows("),
    }
    for name, (effect, route) in table.items():
        body = " ".join(bodies[name].split())
        if name in direct:
            kind, anchor = direct[name]
            assert (effect, route.startswith("– "), anchor in body) == (kind, True, True), name
            continue
        if name == "lumen_service_call":
            assert (effect, route) == ("reads / changes", "`lumen_service_read` / `lumen_service_propose`")
            assert "service_calls::propose_as(" in body
            continue
        if name == "lumen_server_read":
            assert effect == "reads" and route == "Target tool from the read catalogue"
            assert 'row["writes"] == false' in body and "device_read(caller.identity.device, &tool," in body
            continue
        native = route.strip("`")
        spec = contracts[native]
        assert effect == {None: "reads", "proposes": "prepares", "changes": "changes",
                          "records": "changes", "sets_up": "creates a task"}[spec.get("effect")], name
        if name == "lumen_server_translate":
            assert native == name and "translate::paired(" in body
            assert f'.reader_tool(device, "{native}".into()' in (root / "rust/src/translate.rs").read_text()
        elif name == "lumen_service_catalogue":
            assert f'.reader_tool( caller.identity.device, "{native}".into()' in body
        elif name == "lumen_server_propose_change":
            assert native == name and "acts::offered(&mut tx, name, false, None)" in body
        elif "device_read(caller.identity.device, name," in body:
            assert native == name
        else:
            match = re.search(r'\b(?:notify|tasks|projects|inbox)\(\s*("[^"]+"|name|native),'
                              r'|\breader\(\s*db, caller, "[^"]+",\s*("[^"]+"|name),', body)
            assert match, name
            target = next(group for group in match.groups() if group)
            if target == "native":
                branches = re.search(r'let native = if name == "(\w+)" \{ "(\w+)" \} else \{ "(\w+)" \}', body)
                assert branches, name
                target = branches[2] if name == branches[1] else branches[3]
            assert native == (name if target == "name" else target.strip('"')), name


def test_device_only_contracts_are_absent_from_every_run_catalogue(isolated_database):
    from datetime import datetime, timedelta, timezone
    from tool_dispatch import CONTRACT
    from test_rust_subtask import part_of
    from test_rust_wake import conversation, finish, stamp, tasks_of, tick, wake

    owner, user = account()
    watched = conversation(owner, user)
    unwatched = native_worker.running_task(user, watched=False)
    delegated = part_of(user, watched)
    alarm = wake(watched, at=stamp(10))
    finish(watched["id"])
    tick(datetime.now(timezone.utc) + timedelta(minutes=11))
    [started] = tasks_of(alarm["id"])
    with connection() as db:
        woken = db.execute("UPDATE tasks SET state='running', generation=1, lease_until=now()+interval '10 minutes' "
                           "WHERE id=%s RETURNING *", (started["id"],)).fetchone()
    device_only = {name for name, spec in CONTRACT["tools"].items() if spec.get("device_only")}
    # The device endpoint supplies its own schemas. A missing scope marker must also fail this test.
    assert device_only == {name for name, spec in CONTRACT["tools"].items() if "inputSchema" not in spec}
    assert device_only
    for run in [native_worker.running_task(user), unwatched, delegated, woken]:
        offered = names(run)
        assert "lumen_wait" in offered and not device_only & offered
