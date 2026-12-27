"""Actual local worker boundary with persisted tasks, receipts and account isolation."""

import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_tool as tools
from database import connection
from test_account_sync import share
from test_auth import account
from test_drive_sharing import create, grant
from test_project_sync import paired
from test_rust_access import rust_test_database_url
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider_models import runtime as runtime
from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from test_desktop_app_tasks import environment as environment
from test_compose_pdf_jobs import ready as ready


@pytest.mark.skipif(
    not os.getenv("LUMEN_BACKEND_API_IMAGE") and os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") != "1",
    reason="Requires the packaged backend image",
)
def test_packaged_api_worker_uses_fixed_native_binary():
    image = os.environ["LUMEN_BACKEND_API_IMAGE"]
    assert re.fullmatch(r"git\.example.com/lumen/server-api@sha256:[a-f0-9]{64}", image)
    client, user = account()
    task = running(client, user)
    args = {"name": "Packaged native tool"}
    call = receipt(task, "lumen_drive_create_folder", args)
    invocation = json.dumps({'task': str(task['id']), 'call': str(call), 'generation': task['generation']})
    environment = {key: os.environ[key] for key in ('PATH', 'HOME', 'LUMEN_ORIGIN', 'LUMEN_SECRET_KEY') if key in os.environ}
    environment['LUMEN_DATABASE_URL'] = rust_test_database_url()
    binary = "/usr/local/bin/lumen-backend"
    if os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") == "1":
        # Already inside the verified API image. No nested daemon or host socket.
        assert os.environ["LUMEN_RUST_TOOL_BINARY"] == binary
        command = [binary, "tool"]
    else:
        command = ["docker", "run", "--rm", "--network", "host", "--read-only", "--cpus", "2",
                   "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "128", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,size=16m", "-i",
                   "-e", "LUMEN_DATABASE_URL", "-e", "LUMEN_ORIGIN", "-e", "LUMEN_SECRET_KEY",
                   "--entrypoint", binary, image, "tool"]
    proofs = []
    for _ in range(2):
        result = subprocess.run(command, input=invocation, env=environment, text=True, capture_output=True, timeout=35)
        assert result.returncode == 0, 'Installed native tool failed; no database diagnostics exposed'
        proofs.append(json.loads(result.stdout))
    assert proofs[0] == proofs[1] and proofs[0]['result']['id'] == str(call)
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM file_folders WHERE id=%s',(call,)).fetchone()['n'] == 1


@pytest.fixture
def native(drive_tools, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    return drive_tools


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


def test_shared_conversation_cannot_disclose_private_files(native):
    from test_account_sync import share
    from database import DataOwner
    from file_fixtures import immutable_file

    client, user = account()
    _, other = account()
    project = share(user, other)
    personal = create(user, "Personal.txt")
    common = immutable_file(uuid4(), project, user, "Common.txt", b"Synthetic", mime="text/plain")
    task = running(client, user, destination=project)
    result = direct(native, task, receipt(task, "lumen_files_search", {}))
    assert [row["id"] for row in result["result"]] == [str(common["id"])]
    assert str(personal["id"]) not in json.dumps(result)
    # A project with only its owner is still a valid private conversation audience.
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
            (project.project_id, other["id"]),
        )
    rows = direct(native, task, receipt(task, "lumen_files_search", {}))["result"]
    assert {row["id"] for row in rows} == {str(personal["id"]), str(common["id"])}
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
            db.execute("UPDATE assistant_tool_calls SET name='lumen_unregistered_tool' WHERE id=%s", (call,))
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


def test_real_worker_uses_native_search(runtime, monkeypatch):
    from native_worker import dispatch, drain
    from test_rust_provider import allow

    client, _ = runtime
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(Path(__file__).resolve().parents[1] / "server/skills"))
    owner, user = account()
    allow(user)
    client.post("/api/provider", headers=auth(owner), json={
        "provider": "worker", "model": "one", "base_url": "https://model.test/v1",
        "api_key": "synthetic-only-key",
    }).raise_for_status()
    source = create(user, "Native-worker.txt")
    response = client.post(
        "/api/tasks", headers=auth(owner),
        json=dict(prompt="Native worker acceptance", idempotency_key=str(uuid4()))
    )
    response.raise_for_status()
    task = response.json()
    assert dispatch() >= 1
    assert drain("default") >= 1
    actual = client.get("/api/tasks/" + task["id"], headers=auth(owner)).json()
    assert actual["state"] == "completed", actual.get("error")
    assert actual["result"] == "OK"
    with connection(user["id"]) as db:
        [call] = db.execute(
            "SELECT name,state,result FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)
        ).fetchall()
    assert call["name"] == "lumen_files_search"
    assert call["state"] == "completed", call
    assert call["result"][0]["id"] == str(source["id"])


def test_folder_create_list_usage_and_exact_retry(native):
    client, user = account()
    _, foreign = account()
    create(user, "Own.txt")
    create(foreign, "Hidden.txt")
    task = running(client, user)
    args = {"name": "Native folder"}
    call = receipt(task, "lumen_drive_create_folder", args)
    created = tools.invoke(task, "lumen_drive_create_folder", args, call)
    assert created["id"] == str(call)
    assert tools.invoke(task, "lumen_drive_create_folder", args, call) == created
    for name, path in [("lumen_drive_folders", "/api/file-folders"), ("lumen_storage_usage", "/api/files-storage")]:
        proof = receipt(task, name, {})
        expected = client.get(path)
        expected.raise_for_status()
        assert direct(native, task, proof) == {"result": expected.json()}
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
    suffix = "/versions" if name == "lumen_files_versions" else ""
    expected = client.get("/api/files/" + args["id"] + suffix)
    expected.raise_for_status()
    fields = expected.json()
    if name == "lumen_drive_info":
        fields["open_url"] = "/?app=reader&file=" + args["id"]
    assert direct(native, task, call) == {"result": fields}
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
    expected = client.get("/api/files/" + args["id"] + "/versions")
    expected.raise_for_status()
    assert direct(native, task, proof) == {"result": expected.json()}
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET artifact_id=NULL WHERE id=%s", (previous["id"],))
    assert direct(native, task, receipt(task, "lumen_files_versions", args))["status"] == 404


def test_native_edits_keep_revision_bytes_and_automation_origin(native):
    client, user = account()
    file = create(user)
    folder = client.post("/api/file-folders", json={"name": "Destination"}).json()
    task = running(client, user)
    origin = ["a" * 24, "b" * 24]
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE tasks SET engine_trace=%s WHERE id=%s", (Jsonb({"automation_origin": origin}), task["id"])
        )
    for action, extra in [
        ("rename", {"name": "Renamed.txt"}),
        ("move", {"folder_id": folder["id"]}),
    ]:
        args = {"id": str(file["id"]), "revision": file["revision"], "action": action, **extra}
        proof = receipt(task, "lumen_drive_edit", args)
        changed = tools.invoke(task, "lumen_drive_edit", args, proof)
        assert changed["revision"] == file["revision"] + 1
        assert changed["sha256"] == file["sha256"]
        visible = client.get("/api/files/" + changed["id"]).json()
        assert visible == changed and changed["family"] == str(file["family"])
        assert direct(native, task, proof)["status"] == 409
        file = changed
    with connection(user["id"]) as db:
        origins = db.execute(
            "SELECT payload->'automation_origin' origin FROM events WHERE payload->>'family'=%s ORDER BY id",
            (str(file["family"]),),
        ).fetchall()
    assert len(origins) == 2 and all(row["origin"] == origin for row in origins)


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
    assert direct(native, task, receipt(task, "lumen_drive_copy", args))["status"] == 404
    assert reader.get("/api/files/" + copied["id"] + "/content").content == ready["raw"]


def test_mcp_read_uses_native_device_authority_without_fake_tasks(native, rust_server):
    from test_rust_mcp_paired import call, post, value

    client, user = account()
    _, device = paired(client, ["tasks", "drive", "artifacts"])
    file = create(user, "MCP.txt")

    def read(name, arguments):
        return call(rust_server, device, "lumen_server_read", {"name": name, "arguments": arguments})

    names = {
        "lumen_files_search": {},
        "lumen_files_versions": {"id": str(file["id"])},
        "lumen_drive_info": {"id": str(file["id"])},
        "lumen_storage_usage": {},
        "lumen_drive_folders": {},
    }
    with connection() as db:
        before = db.execute("SELECT count(*) n FROM tasks").fetchone()["n"]
    results = {name: value(read(name, args))["result"] for name, args in names.items()}
    for name in ("lumen_files_search", "lumen_files_versions"):
        assert [r["id"] for r in results[name]] == [str(file["id"])]
    assert results["lumen_drive_info"]["id"] == str(file["id"])
    assert results["lumen_drive_folders"] == [] and results["lumen_storage_usage"]
    assert read("lumen_drive_create_folder", {"name": "No write"})["isError"]
    for name, arguments in (("lumen_trash_list", {}),
                            ("lumen_drive_edit", {"id": str(file["id"]), "revision": 1, "action": "rename", "name": "x"}),
                            ("lumen_trash", {"action": "trash", "items": [{"kind": "file", "id": str(file["id"]), "revision": 1}]})):
        assert read(name, arguments)["isError"]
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

    denied = post(rust_server, device, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "lumen_server_read", "arguments": {"name": "lumen_files_search", "arguments": {}}},
    })
    assert denied.status_code == 401


def test_mobile_tool_expiry_and_photo_grants(native):
    from test_mobile_scopes import paired_mobile

    client, user, mobile, device = paired_mobile()
    file = create(user, "Phone.txt")
    task = running(client, user, device)
    args = {"id": str(file["id"])}
    proof = receipt(task, "lumen_drive_info", args)
    expected = mobile.get("/api/files/" + args["id"])
    expected.raise_for_status()
    fields = {**expected.json(), "open_url": "/?app=reader&file=" + args["id"]}
    assert direct(native, task, proof) == {"result": fields}
    with connection() as db:
        db.execute(
            "UPDATE devices SET capabilities=ARRAY['tasks','drive','artifacts']::text[] WHERE id=%s",
            (device,),
        )
    assert direct(native, task, receipt(task, "lumen_files_versions", args))["status"] == 403
    assert direct(native, task, receipt(task, "lumen_storage_usage", {}))["status"] == 403
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device,))
    assert direct(native, task, receipt(task, "lumen_drive_info", args))["status"] == 403
