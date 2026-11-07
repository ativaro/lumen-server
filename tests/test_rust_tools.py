"""Actual local worker boundary with persisted tasks, receipts and account isolation."""

import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from server import assistant_tools as tools
from server.db import connection
from test_auth import account
from test_drive_sharing import create, grant
from test_project_sync import paired
from test_rust_access import rust_test_database_url
from test_desktop_app_tasks import environment as environment
from test_compose_pdf_jobs import ready as ready


@pytest.fixture
def native(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["cargo", "build", "--locked", "--quiet", "--manifest-path", str(root / "rust/Cargo.toml")],
        check=True,
        timeout=180,
    )
    target = Path(os.environ.get("CARGO_TARGET_DIR", root / "rust/target")) / "debug/lumen-backend"
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    return target


def running(client, user, device=None, destination=None):
    response = client.post(
        "/api/tasks", json=dict(prompt="Synthetic file tool contract", idempotency_key=str(uuid4()))
    )
    response.raise_for_status()
    identity = response.json()["id"]
    with connection(user["id"]) as db:
        return db.execute(
            "UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes',tool_device_id=%s,data_owner=%s WHERE id=%s RETURNING *",
            (device, destination or user["data_owner"], identity),
        ).fetchone()


def receipt(task, name, arguments):
    identity = uuid4()
    with connection(task["actor_id"]) as db:
        db.execute(
            "INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,%s,%s)",
            (identity, task["id"], task["data_owner"], task["actor_id"], name, Jsonb(arguments)),
        )
    return identity


def direct(binary, job, call, **changes):
    payload = dict(task=str(job["id"]), call=str(call), generation=job["generation"]) | changes
    result = subprocess.run(
        [str(binary), "tool"],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
        timeout=20,
    )
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", ["lumen_files_search", "lumen_drive_search"])
def test_search_parity_and_receipt_dispatch(native, monkeypatch, name):
    client, user = account()
    other, foreign = account()
    own = create(user, "100%_plan.txt")
    shared = create(foreign, "Granted.txt")
    create(foreign, "Private.txt")
    grant(other, shared, user)
    task = running(client, user)
    for arguments in ({}, {"query": "%_"}, {"query": "missing"}, {"offset": 50}):
        call = receipt(task, name, arguments)
        expected = tools.invoke(task, name, arguments, call)
        before = time.monotonic()
        result = direct(native, task, call)
        assert time.monotonic() - before < 2, "Local tool boundary exceeds the page interaction budget"
        assert result == {"result": expected}
        with monkeypatch.context() as enabled:
            enabled.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
            assert tools.invoke(task, name, arguments, call) == expected
    assert {row["id"] for row in direct(native, task, receipt(task, name, {}))["result"]} == {
        str(own["id"]),
        str(shared["id"]),
    }


def test_shared_conversation_cannot_disclose_private_files(native):
    from test_account_sync import share
    from server.data_ownership import DataOwner
    from server.files import immutable_file

    client, user = account()
    _, other = account()
    project = share(user, other)
    personal = create(user, "Personal.txt")
    common = immutable_file(uuid4(), project, user, "Common.txt", b"Synthetic", mime="text/plain")
    task = running(client, user, destination=project)
    result = direct(native, task, receipt(task, "lumen_files_search", {}))
    assert [row["id"] for row in result["result"]] == [str(common["id"])]
    assert str(personal["id"]) not in json.dumps(result)
    assert direct(native, task, receipt(task, "lumen_drive_search", {}))["status"] == 403
    # A project with only its owner is still a valid private conversation audience.
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
            (project.project_id, other["id"]),
        )
    assert direct(native, task, receipt(task, "lumen_drive_search", {}))["result"]
    assert isinstance(user["data_owner"], DataOwner)


@pytest.mark.parametrize(
    "change", ["generation", "lease", "state", "active", "receipt", "task", "arguments", "unknown"]
)
def test_native_rejects_stale_or_mismatched_authority(native, change):
    client, user = account()
    task = running(client, user)
    call = receipt(task, "lumen_files_search", {})
    kwargs = {}
    with connection() as db:
        if change == "generation":
            kwargs["generation"] = 2
        elif change == "lease":
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        elif change == "state":
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        elif change == "active":
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        elif change == "receipt":
            db.execute("UPDATE assistant_tool_calls SET state='completed' WHERE id=%s", (call,))
        elif change == "task":
            kwargs["task"] = str(uuid4())
        elif change == "arguments":
            db.execute(
                "UPDATE assistant_tool_calls SET arguments=%s WHERE id=%s", (Jsonb({"offset": -1}), call)
            )
        elif change == "unknown":
            db.execute("UPDATE assistant_tool_calls SET name='lumen_notes_search' WHERE id=%s", (call,))
    result = direct(native, task, call, **kwargs)
    assert result["status"] in (409, 422), result
    assert "result" not in result


def test_device_revocation_and_no_fallback(native, monkeypatch):
    client, user = account()
    _, device = paired(client, ["tasks", "artifacts", "drive"])
    task = running(client, user, device["id"])
    call = receipt(task, "lumen_files_search", {})
    assert direct(native, task, call) == {"result": []}
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert direct(native, task, call)["status"] == 403
    plain = running(client, user)
    proof = receipt(plain, "lumen_files_search", {})
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", "/no-such-native-tool")
    with pytest.raises(FileNotFoundError):
        tools.invoke(plain, "lumen_files_search", {}, proof)
    with pytest.raises(HTTPException) as denied:
        tools.invoke(plain, "lumen_files_search", {"query": "mismatch"}, proof)
    assert denied.value.status_code == 409


def test_real_worker_uses_native_search(native, monkeypatch):
    from server import worker

    client, user = account()
    source = create(user, "Native-worker.txt")
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    choices = iter(
        [
            dict(action="tool", tool="lumen_files_search", arguments={"query": "Native-worker"}),
            dict(action="answer", text="Synthetic search completed"),
        ]
    )
    monkeypatch.setattr(worker, "respond", lambda *_: json.dumps(next(choices)))
    response = client.post(
        "/api/tasks", json=dict(prompt="Find the synthetic file", idempotency_key=str(uuid4()))
    )
    response.raise_for_status()
    task = response.json()
    worker.execute(task["id"])
    actual = client.get("/api/tasks/" + task["id"]).json()
    assert actual["state"] == "completed", actual
    with connection(user["id"]) as db:
        call = db.execute(
            "SELECT state,result FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)
        ).fetchone()
    assert call["state"] == "completed", call
    assert call["result"][0]["id"] == str(source["id"])


def test_folder_create_list_usage_and_exact_retry(native, monkeypatch):
    client, user = account()
    _, foreign = account()
    create(user, "Own.txt")
    create(foreign, "Hidden.txt")
    task = running(client, user)
    args = {"name": "Native folder"}
    call = receipt(task, "lumen_drive_create_folder", args)
    with monkeypatch.context() as enabled:
        enabled.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
        created = tools.invoke(task, "lumen_drive_create_folder", args, call)
        assert created["id"] == str(call)
        assert tools.invoke(task, "lumen_drive_create_folder", args, call) == created
    for name in ["lumen_drive_folders", "lumen_storage_usage"]:
        proof = receipt(task, name, {})
        assert direct(native, task, proof) == {"result": tools.invoke(task, name, {}, proof)}
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM file_folders WHERE id=%s", (call,)).fetchone()["n"] == 1
        assert (
            db.execute(
                "SELECT count(*) n FROM events WHERE kind='folder.created' AND payload->>'id'=%s",
                (str(call),),
            ).fetchone()["n"]
            == 1
        )


@pytest.mark.parametrize("name", ["lumen_drive_info", "lumen_files_versions"])
def test_file_metadata_and_versions_preserve_audience(native, name):
    from test_account_sync import share

    client, user = account()
    other, foreign = account()
    file = create(foreign)
    grant(other, file, user)
    task = running(client, user)
    args = {"id": str(file["id"])}
    call = receipt(task, name, args)
    assert direct(native, task, call) == {"result": tools.invoke(task, name, args, call)}
    group = share(user, foreign)
    together = running(client, user, destination=group)
    assert direct(native, together, receipt(together, name, args))["status"] == 403


def test_native_versions_rechecks_artifact_provenance(native):
    from test_rust_files import publish

    client, user = account()
    previous = running(client, user)
    identity = publish(user, previous["id"])
    task = running(client, user)
    args = {"id": str(identity)}
    proof = receipt(task, "lumen_files_versions", args)
    assert direct(native, task, proof) == {"result": tools.invoke(task, "lumen_files_versions", args, proof)}
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET artifact_id=NULL WHERE id=%s", (previous["id"],))
    assert direct(native, task, proof)["status"] == 404


def test_native_edits_keep_revision_bytes_and_automation_origin(native, monkeypatch):
    client, user = account()
    file = create(user)
    folder = client.post("/api/file-folders", json={"name": "Destination"}).json()
    task = running(client, user)
    origin = ["a" * 24, "b" * 24]
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE tasks SET engine_trace=%s WHERE id=%s", (Jsonb({"automation_origin": origin}), task["id"])
        )
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
    for action, extra in [
        ("rename", {"name": "Renamed.txt"}),
        ("move", {"folder_id": folder["id"]}),
        ("trash", {}),
        ("restore", {}),
    ]:
        args = {"id": str(file["id"]), "revision": file["revision"], "action": action, **extra}
        proof = receipt(task, "lumen_drive_edit", args)
        changed = tools.invoke(task, "lumen_drive_edit", args, proof)
        assert changed["revision"] == file["revision"] + 1
        assert changed["sha256"] == file["sha256"]
        assert client.get("/api/files/" + changed["id"]).json() == changed
        assert direct(native, task, proof)["status"] == 409
        file = changed
    with connection(user["id"]) as db:
        origins = db.execute(
            "SELECT payload->'automation_origin' origin FROM events WHERE payload->>'family'=%s ORDER BY id",
            (str(file["family"]),),
        ).fetchall()
    assert len(origins) == 4 and all(row["origin"] == origin for row in origins)


def test_native_copy_exact_bytes_retry_and_permissions(native, ready, monkeypatch):
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    from test_drive_document_actions import source
    from test_drive_sharing import endpoint

    original = source(ready)
    client = ready["owner"]
    reader, recipient = account()
    access = grant(client, original, recipient)
    task = running(reader, recipient)
    args = {"id": str(original["id"]), "revision": original["revision"], "name": "Copy.pdf"}
    proof = receipt(task, "lumen_drive_copy", args)
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
    copied = tools.invoke(task, "lumen_drive_copy", args, proof)
    assert copied == tools.invoke(task, "lumen_drive_copy", args, proof)
    assert copied["id"] == str(proof) and copied["saved_from"] == str(original["id"])
    assert reader.get("/api/files/" + copied["id"] + "/content").content == ready["raw"]

    assert client.get("/api/files/" + str(original["id"]) + "/content").content == ready["raw"]
    edit = {
        "id": str(original["id"]),
        "revision": original["revision"],
        "action": "rename",
        "name": "Forbidden.pdf",
    }
    assert direct(native, task, receipt(task, "lumen_drive_edit", edit))["status"] == 403
    client.delete(
        endpoint("file", original["id"]) + "/" + access["id"], params={"revision": 1}
    ).raise_for_status()
    assert direct(native, task, proof)["status"] == 404
    assert reader.get("/api/files/" + copied["id"] + "/content").content == ready["raw"]


def test_mcp_read_uses_native_device_authority_without_fake_tasks(native, monkeypatch):
    from server import mcp
    from server.devices import token_user

    client, user = account()
    _, device = paired(client, ["tasks", "drive", "artifacts"])
    file = create(user, "MCP.txt")
    principal = token_user(device["token"])
    token = mcp.caller.set(principal)
    try:
        names = {
            "lumen_files_search": {},
            "lumen_drive_search": {},
            "lumen_files_versions": {"id": str(file["id"])},
            "lumen_drive_info": {"id": str(file["id"])},
            "lumen_storage_usage": {},
            "lumen_drive_folders": {},
        }
        expected = {name: mcp.lumen_server_read(name, args) for name, args in names.items()}
        with connection() as db:
            before = db.execute("SELECT count(*) n FROM tasks").fetchone()["n"]
        monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(native))
        assert {name: mcp.lumen_server_read(name, args) for name, args in names.items()} == expected
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_drive_create_folder", {"name": "No write"})
        forged = {
            "device": device["id"],
            "name": "lumen_drive_create_folder",
            "arguments": {"name": "No write"},
        }
        result = subprocess.run(
            [str(native), "tool"],
            input=json.dumps(forged),
            text=True,
            capture_output=True,
            check=True,
            timeout=20,
        )
        assert json.loads(result.stdout)["status"] == 403
        with connection() as db:
            assert db.execute("SELECT count(*) n FROM tasks").fetchone()["n"] == before
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_files_search", {})
    finally:
        mcp.caller.reset(token)


def test_mobile_tool_expiry_and_photo_grants(native, monkeypatch):
    from test_mobile_scopes import paired_mobile

    client, user, mobile, device = paired_mobile()
    file = create(user, "Phone.txt")
    task = running(client, user, device)
    args = {"id": str(file["id"])}
    proof = receipt(task, "lumen_drive_info", args)
    assert direct(native, task, proof) == {"result": tools.invoke(task, "lumen_drive_info", args, proof)}
    with connection() as db:
        db.execute(
            "UPDATE devices SET capabilities=ARRAY['tasks','drive','artifacts']::text[] WHERE id=%s",
            (device,),
        )
    assert direct(native, task, receipt(task, "lumen_files_versions", args))["status"] == 403
    assert direct(native, task, receipt(task, "lumen_storage_usage", {}))["status"] == 403
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device,))
    assert direct(native, task, proof)["status"] == 403
