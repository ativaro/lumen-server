"""Conversation views preserve current task, source and app authority on the wire."""

from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


def create(client, **kwargs):
    response = client.post(
        "/api/tasks",
        json={"prompt": "Synthetic conversation 日本語", "idempotency_key": str(uuid4()), **kwargs},
    )
    assert response.status_code == 200, response.text
    return response.json()


def earlier_script(owner):
    """A script task of an earlier version (a kind of its own, no tools): nothing creates one now, it stays readable."""
    job = create(owner)
    with connection() as db:
        db.execute("UPDATE tasks SET kind='radio_script',tools_enabled=false WHERE id=%s", (job["id"],))
    return job


def same(rust_server, client, path, **params):
    expected = client.get(path, params=params)
    actual = rust_server.get(path, params=params, headers=auth(client))
    assert actual.status_code == expected.status_code, (path, actual.text, expected.text)
    if actual.status_code == 200:
        assert actual.json() == expected.json(), path
    return actual


def test_native_task_list_detail_conversation_and_history(rust_server):
    owner, user = account()
    foreign, _ = account()
    roots = [create(owner, prompt=f"Topic {n}") for n in range(7)]
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state='completed',result='Answer 日本語' WHERE id=ANY(%s::uuid[])",
            ([r["id"] for r in roots],),
        )
    child = create(owner, parent_id=roots[0]["id"])
    hidden = create(owner)
    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (hidden["id"],))
    for client in [owner, foreign]:
        for path in [
            "/api/tasks",
            "/api/conversations",
            f"/api/conversations/{roots[0]['id']}",
            f"/api/tasks/{child['id']}",
            f"/api/tasks/{child['id']}/history",
            f"/api/tasks/{child['id']}/events",
        ]:
            same(rust_server, client, path)
    first = same(rust_server, owner, "/api/conversations").json()
    same(rust_server, owner, "/api/conversations", before=first["next"])
    same(rust_server, owner, "/api/tasks", include_dismissed=True, limit=2)
    with connection() as db:
        db.execute(
            "UPDATE tasks SET history_snapshot=%s WHERE id=%s",
            (
                Jsonb(
                    [
                        dict(
                            id=str(uuid4()),
                            parent_id=None,
                            prompt="Old",
                            result="Snapshot",
                            state="completed",
                        )
                    ]
                ),
                roots[0]["id"],
            ),
        )
    same(rust_server, owner, f"/api/tasks/{child['id']}/history")


@pytest.mark.parametrize("limit", ["0", "501", "bogus", "1.5"])
def test_native_task_list_rejects_bad_limits(rust_server, limit):
    owner, _ = account()
    assert rust_server.get("/api/tasks", params={"limit": limit}, headers=auth(owner)).status_code == 422


def test_native_mobile_task_views_hide_disallowed_audio(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_mobile_audio import scopes

    owner, user, mobile, device = paired_mobile()
    regular = create(owner)
    audio = earlier_script(owner)
    for grants in [["tasks"], ["tasks", "media"]]:
        scopes(owner, device, grants)
        same(rust_server, mobile, "/api/tasks")
        same(rust_server, mobile, "/api/tasks/" + regular["id"])
        same(rust_server, mobile, "/api/tasks/" + audio["id"])
    scopes(owner, device, [])
    assert rust_server.get("/api/tasks", headers=auth(mobile)).status_code == 403


@pytest.mark.parametrize("app", ["notes", "projects", "code", "audio", "inbox", "compose", "vault"])
def test_native_app_task_readers_keep_their_scope(rust_server, app):
    from test_desktop_app_scopes import grant_all

    owner, user, device, native = grant_all()
    path = "/api/devices/" + device["id"] + "/data-access"
    revision = owner.get(path).json()["revision"]
    assert (
        owner.put(
            path,
            json=dict(
                revision=revision,
                areas=[
                    "notes",
                    "projects",
                    "code",
                    "translate",
                    "media",
                    "inbox",
                    "vault_sync",
                    "tasks",
                    "artifacts",
                ],
            ),
        ).status_code
        == 200
    )
    from test_desktop_app_scopes import app_ticket
    from test_desktop_app_session import web, EXCHANGE

    client = web()
    exchanged = client.post(EXCHANGE, json=app_ticket(native, user, device, app))
    assert exchanged.status_code == 200, exchanged.text
    client.headers["X-Lumen-CSRF"] = exchanged.json()["csrf"]
    ordinary = create(owner)
    for path in ["/api/tasks", "/api/conversations", "/api/tasks/" + ordinary["id"]]:
        same(rust_server, client, path)


def test_native_compose_task_stays_bound_to_original_contract(rust_server):
    from test_desktop_app_scopes import grant_all, app_client

    owner, user, device, native = grant_all()
    path = "/api/devices/" + device["id"] + "/data-access"
    revision = owner.get(path).json()["revision"]
    assert (
        owner.put(
            path,
            json=dict(
                revision=revision,
                areas=[
                    "notes",
                    "projects",
                    "code",
                    "translate",
                    "media",
                    "inbox",
                    "vault_sync",
                    "tasks",
                    "artifacts",
                ],
            ),
        ).status_code
        == 200
    )
    client = app_client(native, user, device, "compose")
    result = client.post(
        "/api/translate", json=dict(text="Bonjour", language="Deutsch", idempotency_key=str(uuid4()))
    )
    assert result.status_code == 200, result.text
    task = result.json()
    same(rust_server, client, "/api/tasks")
    same(rust_server, client, "/api/tasks/" + task["id"])
    with connection() as db:
        db.execute("UPDATE tasks SET tools_enabled=true WHERE id=%s", (task["id"],))
    same(rust_server, client, "/api/tasks/" + task["id"])


def test_native_project_app_reads_its_bound_conversation(rust_server):
    from test_desktop_app_scopes import grant_all, app_client

    owner, user, device, native = grant_all()
    path = "/api/devices/" + device["id"] + "/data-access"
    revision = owner.get(path).json()["revision"]
    assert (
        owner.put(
            path, json=dict(revision=revision, areas=["projects", "tasks", "notes", "drive"])
        ).status_code
        == 200
    )
    client = app_client(native, user, device, "projects")
    project = owner.post(
        "/api/project-collections", json=dict(id=str(uuid4()), title="Synthetic project")
    ).json()
    response = client.post(
        "/api/project-collections/" + project["id"] + "/questions",
        json=dict(
            request_id=str(uuid4()),
            revision=project["revision"],
            question="Summarize the project",
            project_chat=True,
            sources=[],
        ),
    )
    assert response.status_code == 200, response.text
    job = response.json()["task"]
    for path in [
        "/api/tasks/" + job["id"],
        "/api/tasks/" + job["id"] + "/history",
        "/api/conversations/" + job["conversation_id"],
    ]:
        same(rust_server, client, path)
    with connection() as db:
        db.execute("UPDATE tasks SET tool_device_id=NULL WHERE id=%s", (job["id"],))
    same(rust_server, client, "/api/tasks/" + job["id"])


def test_native_code_app_reads_exact_plan_binding(rust_server):
    from test_desktop_code_delegation import environment
    from test_desktop_code_plan_tasks import prepared

    owner, user, device, native, client, actor = environment()
    task = prepared(user, actor)
    same(rust_server, client, "/api/tasks/" + str(task["id"]))
    with connection() as db:
        db.execute("UPDATE tasks SET tools_enabled=true WHERE id=%s", (task["id"],))
    same(rust_server, client, "/api/tasks/" + str(task["id"]))


def test_native_audio_app_reads_its_own_script(rust_server):
    from test_desktop_app_session import paired
    from test_desktop_audio import scopes, connect

    owner, user, device, native = paired()
    scopes(owner, device, ["media", "tasks", "drive", "artifacts", "memory"])
    client = connect(native, user, device)
    response = client.post(
        "/api/media/script",
        json=dict(mode="radio", text="Synthetic source text", idempotency_key=str(uuid4())),
    )
    assert response.status_code == 200, response.text
    job = response.json()
    same(rust_server, client, "/api/tasks/" + job["id"])
    same(rust_server, client, "/api/tasks/" + job["id"] + "/history")


def test_native_inbox_app_keeps_private_context_out_of_public_response(rust_server):
    from test_desktop_inbox import connect

    owner, user = account()
    device, client = connect(owner, user, ["inbox", "tasks"])
    response = client.post(
        "/api/inbox/chat", json=dict(area="preferences", prompt="Explain settings", operation_id=str(uuid4()))
    )
    assert response.status_code == 200, response.text
    job = response.json()
    same(rust_server, client, "/api/tasks/" + job["id"])
    same(rust_server, client, "/api/tasks/" + job["id"] + "/history")
    same(rust_server, client, "/api/tasks/" + job["id"] + "/events")
    assert not any(
        ref["kind"] == "inbox"
        for ref in rust_server.get("/api/tasks/" + job["id"], headers=auth(client)).json()["attachments"]
    )


def test_native_mobile_keeps_changed_source_conflict(rust_server):
    from file_fixtures import immutable_file
    from database import DataOwner
    from test_mobile_scopes import paired_mobile

    owner, user, mobile, device = paired_mobile()
    source = immutable_file(uuid4(), DataOwner(user["id"]), user, "Source.txt", b"Synthetic source")
    job = earlier_script(owner)
    reference = dict(kind="file", id=str(source["id"]), revision=1, mode="reference")
    with connection() as db:
        db.execute("UPDATE tasks SET attachments=%s WHERE id=%s", (Jsonb([reference]), job["id"]))
        db.execute("UPDATE files SET version=version+1 WHERE id=%s", (source["id"],))
    assert owner.get("/api/tasks/" + job["id"]).status_code == 200
    expected = mobile.get("/api/tasks/" + job["id"])
    assert expected.status_code == 409, expected.text
    same(rust_server, mobile, "/api/tasks/" + job["id"])


def test_native_bearer_conversation_read_receipt_and_revocation(rust_server):
    from fastapi.testclient import TestClient
    from gateway_app import app

    owner, user = account()
    foreign, other = account()
    device = owner.post("/api/devices", json=dict(name="Synthetic reader")).json()
    other_device = foreign.post("/api/devices", json=dict(name="Synthetic foreign reader")).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    outsider = TestClient(app, headers={"Authorization": "Bearer " + other_device["token"]})
    key = str(uuid4())
    submitted = native.post("/bridge/tasks", json=dict(prompt="Synthetic bearer read", idempotency_key=key))
    assert submitted.status_code == 200, submitted.text
    job = submitted.json()
    paths = [
        "/bridge/conversations",
        "/bridge/tasks/" + job["id"],
        "/bridge/tasks/" + job["id"] + "/history",
        "/bridge/task-receipts/" + key,
        "/bridge/task-receipts/" + str(uuid4()),
    ]
    for client in [native, outsider]:
        for path in paths:
            expected = client.get(path)
            actual = rust_server.get(path, headers=dict(client.headers))
            assert actual.status_code == expected.status_code, (path, actual.text, expected.text)
            if expected.status_code == 200:
                assert actual.json() == expected.json(), path
    assert rust_server.get(paths[0], headers=auth(owner)).status_code == 401
    assert rust_server.get("/api/tasks/" + job["id"], headers=dict(native.headers)).status_code == 401
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert rust_server.get(paths[0], headers=dict(native.headers)).status_code == 401
