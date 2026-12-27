"""Paired approval previews are tied to the actual readable task and capability."""

from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import pytest

from database import connection
from test_auth import account
from test_proposals import proposal
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer


KEYS = {}


def test_the_panels_beside_a_waiting_request_have_their_own_react_keys():
    """Two siblings under one React key repeat their blocks: a waiting task showed its receipts twice and more."""
    source = (Path(__file__).resolve().parents[1] / "web/src/task-center.tsx").read_text()
    keys = re.findall(r"<(?:ToolActivity|MemorySources|ToolApprovals) key=\{([^}]*)\}", source)
    assert len(keys) == 4 and len(set(keys)) == 4, keys


def device(owner, permissions):
    """A desktop connected in the browser: the device token reads the previews; the person's yes comes from the
    desktop with its own key (`decision`), as a program holding the token alone cannot say it."""
    from test_desktop_seat import keyed_device

    row = keyed_device(owner, "Approval tests", permissions)
    KEYS[row["token"]] = row["seat_token"]
    return row, {"Authorization": "Bearer " + row["token"]}


def decision(native, headers, change, allow=True, task=None):
    key = KEYS[headers["Authorization"].split(" ", 1)[1]]
    return native.post(
        "/bridge/tasks/" + str(task or change["task_id"]) + "/approvals/proposal/" + str(change["id"]),
        headers={"Authorization": "Bearer " + key},
        json={"allow": allow},
    )


def test_native_decision_applies_only_the_previewed_note_revision(rust_server):
    owner, user = account()
    note = owner.post(
        "/api/documents", json={"title": "Before", "body": "Original", "ai_allowed": True}
    ).json()
    change = proposal(owner, user, note)
    _, headers = device(owner, ["tasks", "approvals"])
    answer = decision(rust_server, headers, change)
    assert answer.status_code == 200, answer.text
    assert answer.json()["body"] == change["body"] and answer.json()["revision"] == 2
    assert decision(rust_server, headers, change).status_code == 409
    owner.patch(
        "/api/documents/" + note["id"], json={"revision": 2, "title": "Before", "body": "Before the proposal"}
    ).raise_for_status()
    next_change = proposal(owner, user, owner.get("/api/documents/" + note["id"]).json())
    # What the proposal would replace is no longer there: refused, not merged (`proposal_decision::rebase`).
    owner.patch(
        "/api/documents/" + note["id"], json={"revision": 3, "title": "Manual", "body": "Must remain"}
    ).raise_for_status()
    assert decision(rust_server, headers, next_change).status_code == 409
    assert owner.get("/api/documents/" + note["id"]).json()["body"] == "Must remain"


def test_native_decision_needs_capability_and_exact_task(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    second = proposal(owner, user)
    _, limited = device(owner, ["tasks"])
    assert decision(rust_server, limited, change).status_code == 403
    _, headers = device(owner, ["tasks", "approvals"])
    assert decision(rust_server, headers, change, task=second["task_id"]).status_code == 404
    answer = decision(rust_server, headers, change, allow=False)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ok": True}
    assert decision(rust_server, headers, change).status_code == 409
    with connection() as db:
        assert (
            db.execute("SELECT state FROM proposals WHERE id=%s", (change["id"],)).fetchone()["state"]
            == "revoked"
        )


def test_native_decision_remembers_then_forgets_with_retained_text_erased(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    _, headers = device(owner, ["tasks", "approvals"])
    answer = decision(rust_server, headers, change)
    assert answer.status_code == 200, answer.text
    memory = answer.json()
    assert memory["kind"] == "memory" and memory["confirmed"]
    task = owner.post(
        "/api/tasks", json={"kind": "assistant", "prompt": "Forget", "idempotency_key": str(uuid4())}
    ).json()
    forgetting = owner.post(
        "/api/tasks/" + task["id"] + "/proposals",
        json={
            "operation": "forget",
            "document_id": memory["id"],
            "document_revision": memory["revision"],
            "title": memory["title"],
            "body": "",
        },
    )
    assert forgetting.status_code == 200, forgetting.text
    result = decision(rust_server, headers, forgetting.json())
    assert result.status_code == 200, result.text
    assert result.json()["deleted"] and result.json()["body"] == "" and result.json()["title"] == ""
    with connection() as db:
        rows = db.execute(
            "SELECT title,body,memory_meta FROM proposals WHERE document_id=%s", (memory["id"],)
        ).fetchall()
        assert rows and all(
            row["title"] == "" and row["body"] == "" and row["memory_meta"] == {} for row in rows
        )
        assert (
            db.execute(
                "SELECT count(*) AS n FROM memory_forgotten WHERE (data_owner).user_id=%s", (user["id"],)
            ).fetchone()["n"]
            >= 2
        )


def test_native_decision_has_one_winner_and_respects_expiry(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    _, headers = device(owner, ["tasks", "approvals"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: decision(rust_server, headers, change), range(2)))
    assert sorted(r.status_code for r in answers) == [200, 409], [(r.status_code, r.text) for r in answers]
    expired = proposal(owner, user)
    with connection() as db:
        db.execute("UPDATE proposals SET expires=now()-interval '1 second' WHERE id=%s", (expired["id"],))
    assert decision(rust_server, headers, expired).status_code == 409


@pytest.mark.parametrize("attached", [True, False])
def test_native_code_decision_rechecks_original_sources(rust_server, attached):
    from test_desktop_code_delegation import environment
    from test_desktop_code_tools import tool
    from test_desktop_code_tool_runs import run, note
    import tool_dispatch as assistant_tools

    owner, user, original, native, code, actor = environment(("code", "tasks", "memory", "notes"))
    source = note(owner)
    target = note(owner)
    attachments = (
        [{"kind": "note", "id": source["id"], "revision": source["revision"], "mode": "reference"}]
        if attached
        else []
    )
    started = run(code, tool(code), attachments=attachments)
    assert started.status_code == 200, started.text
    task = started.json()
    if not attached:
        with connection() as db:
            task = db.execute(
                "UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                (task["id"],),
            ).fetchone()
        assistant_tools.execute(task, "lumen_notes_read", {"id": source["id"]}, uuid4(), lambda: None)
    change = owner.post(
        "/api/tasks/" + str(task["id"]) + "/proposals",
        json={
            "title": "Updated",
            "body": "Proposed body",
            "document_id": target["id"],
            "document_revision": target["revision"],
        },
    )
    assert change.status_code == 200, change.text
    with connection() as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    _, headers = device(owner, ["tasks", "approvals", "memory", "notes"])
    result = decision(rust_server, headers, change.json())
    assert result.status_code in (403, 409), result.text
    assert owner.get("/api/documents/" + target["id"]).json()["body"] == target["body"]


def test_native_code_decision_keeps_own_approved_revision_chain(rust_server):
    from test_desktop_code_delegation import environment
    from test_desktop_code_tools import tool
    from test_desktop_code_tool_runs import run, note

    owner, user, original, native, code, actor = environment(("code", "tasks", "memory", "notes"))
    source = note(owner)
    started = run(
        code,
        tool(code),
        attachments=[
            {"kind": "note", "id": source["id"], "revision": source["revision"], "mode": "reference"}
        ],
    )
    assert started.status_code == 200, started.text
    task = started.json()
    _, headers = device(owner, ["tasks", "approvals", "memory", "notes"])
    for revision in (1, 2):
        change = owner.post(
            "/api/tasks/" + task["id"] + "/proposals",
            json={
                "title": "Step " + str(revision),
                "body": "Body " + str(revision),
                "document_id": source["id"],
                "document_revision": revision,
            },
        )
        assert change.status_code == 200, change.text
        answer = decision(rust_server, headers, change.json())
        assert answer.status_code == 200, answer.text
        assert answer.json()["revision"] == revision + 1


@pytest.mark.parametrize("mutation", ["file", "grant"])
def test_native_code_decision_rechecks_file_and_producer_capability(rust_server, mutation):
    from test_desktop_code_delegation import environment
    from test_desktop_code_tools import tool
    from test_desktop_code_tool_runs import run, note
    from test_drive_sharing import create

    owner, user, original, native, code, actor = environment(
        ("code", "tasks", "memory", "notes", "drive", "artifacts")
    )
    source = create(user)
    target = note(owner)
    started = run(
        code,
        tool(code),
        attachments=[
            {"kind": "file", "id": str(source["id"]), "revision": source["version"], "mode": "reference"}
        ],
    )
    assert started.status_code == 200, started.text
    change = owner.post(
        "/api/tasks/" + started.json()["id"] + "/proposals",
        json={
            "title": "Updated",
            "body": "From file",
            "document_id": target["id"],
            "document_revision": target["revision"],
        },
    )
    assert change.status_code == 200, change.text
    _, headers = device(owner, ["tasks", "approvals"])
    if mutation == "file":
        with connection() as db:
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
    else:
        with connection() as db:
            db.execute(
                "UPDATE devices SET capabilities=array_remove(capabilities,'drive') WHERE id=%s",
                (original["id"],),
            )
    result = decision(rust_server, headers, change.json())
    assert result.status_code in (403, 404, 409), result.text
    assert owner.get("/api/documents/" + target["id"]).json()["body"] == target["body"]


@pytest.mark.parametrize("mutation", [None, "revision", "source"])
def test_native_code_decision_preserves_read_conversation_provenance(rust_server, mutation):
    from test_desktop_code_delegation import environment
    from test_desktop_code_tools import tool
    from test_desktop_code_tool_runs import run, note
    import tool_dispatch as assistant_tools
    from psycopg.types.json import Jsonb

    owner, user, original, native, code, actor = environment(("code", "tasks", "memory", "notes"))
    source = note(owner)
    target = note(owner)
    prior = owner.post("/api/tasks", json={"prompt": "Read original", "idempotency_key": str(uuid4())}).json()
    started = run(code, tool(code))
    assert started.status_code == 200, started.text
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state='completed',result='Prior result',conversation_id=%s WHERE id=%s",
            (started.json()["id"], prior["id"]),
        )
        db.execute(
            "UPDATE tasks SET attachments=%s WHERE id=%s",
            (
                Jsonb(
                    [
                        {
                            "id": source["id"],
                            "kind": "note",
                            "revision": source["revision"],
                            "mode": "reference",
                        }
                    ]
                ),
                prior["id"],
            ),
        )
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
            (started.json()["id"],),
        ).fetchone()
    assistant_tools.execute(
        task, "lumen_conversation_read", {"view": "turn", "id": prior["id"]}, uuid4(), lambda: None
    )
    change = owner.post(
        "/api/tasks/" + started.json()["id"] + "/proposals",
        json={
            "title": "Updated",
            "body": "Derived from conversation",
            "document_id": target["id"],
            "document_revision": target["revision"],
        },
    )
    assert change.status_code == 200, change.text
    _, headers = device(owner, ["tasks", "approvals"])
    with connection() as db:
        if mutation == "revision":
            db.execute("UPDATE tasks SET result='Changed original answer' WHERE id=%s", (prior["id"],))
        if mutation == "source":
            db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    result = decision(rust_server, headers, change.json())
    if mutation:
        assert result.status_code in (403, 409), result.text
        assert owner.get("/api/documents/" + target["id"]).json()["body"] == target["body"]
    else:
        assert result.status_code == 200, result.text


def test_native_approval_preview_matches_original_and_needs_separate_grant(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    row, headers = device(owner, ["tasks"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    answer = rust_server.get(path, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json() == []
    owner.put(
        "/api/devices/" + row["id"] + "/permissions", json={"capabilities": ["tasks", "approvals"]}
    ).raise_for_status()
    answer = rust_server.get(path, headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json() == owner.get(path, headers=headers).json()
    assert answer.json()[0]["body"] == change["body"]
    with connection() as db:
        assert (
            db.execute("SELECT state FROM proposals WHERE id=%s", (change["id"],)).fetchone()["state"]
            == "pending"
        )


def test_native_approval_preview_hides_other_tasks_and_revoked_device(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    other, _ = account()
    row, headers = device(other, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    assert rust_server.get(path, headers=headers).status_code == 404
    assert rust_server.get("/bridge/tasks/" + str(uuid4()) + "/approvals", headers=headers).status_code == 404
    assert rust_server.get(path).status_code == 401
    owner_device, headers = device(owner, ["tasks", "approvals"])
    owner.delete("/api/devices/" + owner_device["id"]).raise_for_status()
    assert rust_server.get(path, headers=headers).status_code == 401


def test_native_approval_preview_excludes_expired_or_closed_proposals(rust_server):
    owner, user = account()
    change = proposal(owner, user)
    _, headers = device(owner, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    assert len(rust_server.get(path, headers=headers).json()) == 1
    with connection() as db:
        db.execute("UPDATE proposals SET expires=now()-interval '1 second' WHERE id=%s", (change["id"],))
    assert rust_server.get(path, headers=headers).json() == []

    with connection() as db:
        db.execute(
            "UPDATE proposals SET expires=now()+interval '1 hour',state='revoked' WHERE id=%s",
            (change["id"],),
        )
    assert rust_server.get(path, headers=headers).json() == []


def test_native_approval_preview_includes_only_live_service_calls(rust_server, monkeypatch):
    from test_service_access import setup_service
    from database import DataOwner

    owner, user, service = setup_service(monkeypatch, always=True)
    change = proposal(owner, user)
    call = uuid4()
    with connection() as db:
        revision = db.execute("SELECT revision FROM service_access WHERE id=%s", (service["id"],)).fetchone()[
            "revision"
        ]
        db.execute(
            "INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,task_id,task_generation) VALUES(%s,%s,%s,%s,%s,'status','{}',%s,1)",
            (call, service["id"], user["id"], DataOwner(user["id"]), revision, change["task_id"]),
        )
    _, headers = device(owner, ["tasks", "approvals"])
    path = "/bridge/tasks/" + str(change["task_id"]) + "/approvals"
    actual = rust_server.get(path, headers=headers)
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path, headers=headers).json()
    assert [r["kind"] for r in actual.json()] == ["proposal", "call"]
    with connection() as db:
        db.execute("UPDATE service_access SET revoked=true WHERE id=%s", (service["id"],))
    assert [r["kind"] for r in rust_server.get(path, headers=headers).json()] == ["proposal"]


@pytest.mark.parametrize("revoke", [False, True])
def test_native_code_approval_rechecks_real_remote_receipt(peer, rust_server, revoke):
    from test_desktop_code_delegation import environment
    from test_desktop_code_tools import tool
    from test_desktop_code_tool_runs import run, note
    from service_keys import ticket

    owner, user, original, native, code, actor = environment(("code", "tasks", "memory", "notes", "services"))
    # The Code window of the person's desktop holds a session issued with her own key of it (migration 264): the
    # run is hers and watched, as a remote tool of a run nobody watches would be refused.
    with connection() as db:
        db.execute("UPDATE desktop_app_logins SET seated=true WHERE device_id=%s", (original["id"],))
    service = owner.post(
        "/api/services/mcp",
        json=dict(
            id=str(uuid4()),
            revision=0,
            title="Synthetic approval MCP",
            url=peer["origin"] + "/mcp",
            headers={"Authorization": "Bearer synthetic-mcp-secret"},
            allow_tools=True,
        ),
    )
    assert service.status_code == 200, service.text
    service = service.json()
    target = note(owner)
    started = run(code, tool(code))
    assert started.status_code == 200, started.text
    change = owner.post(
        "/api/tasks/" + started.json()["id"] + "/proposals",
        json=dict(
            title="Approved result",
            body="Derived from remote tool",
            document_id=target["id"],
            document_revision=target["revision"],
        ),
    )
    assert change.status_code == 200, change.text
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
            (started.json()["id"],),
        ).fetchone()
    response = rust_server.post(
        "/api/internal/remote-mcp/" + service["id"],
        headers={
            "Authorization": "Bearer " + ticket(task, service, "remote-mcp"),
            "Content-Type": "application/json",
        },
        json=dict(
            jsonrpc="2.0", id=7, method="tools/call", params=dict(name="read_state", arguments={"limit": 2})
        ),
    )
    assert response.status_code == 200, response.text
    methods = list(peer["methods"])
    if revoke:
        owner.delete("/api/services/" + service["id"]).raise_for_status()
    _, headers = device(owner, ["tasks", "approvals"])
    result = decision(rust_server, headers, change.json())
    assert peer["methods"] == methods, "Approval must not reissue the remote tool"
    if revoke:
        assert result.status_code in (403, 404, 409), result.text
        assert owner.get("/api/documents/" + target["id"]).json()["body"] == target["body"]
    else:
        assert result.status_code == 200, result.text
