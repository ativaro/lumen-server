"""File-read HTTP parity with real RLS, bindings and current app/device sessions."""

from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from server.db import connection
from test_auth import account
from test_drive_sharing import create, grant, endpoint
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_artifact_reads import published as published
from test_desktop_audio import audio as audio, script
from test_rust_audio import native_data as native_data  # noqa: F401
from test_compose_pdf_jobs import ready as ready
from test_inbox_tasks import inbox_target as inbox_target

SUFFIXES = ("", "/access", "/activity", "/versions")


def compare(rust, client, identity, status=200):
    results = {}
    for suffix in SUFFIXES:
        path = "/api/files/" + str(identity) + suffix
        expected = client.get(path)
        actual = rust.get(path, headers=auth(client))
        assert actual.status_code == expected.status_code == status, (suffix, actual.text, expected.text)
        assert actual.json() == expected.json(), (suffix, actual.text, expected.text)
        assert actual.headers["cache-control"] == "no-store"
        assert all(key not in actual.text for key in ("owner_user_id", "owner_project_id", "data_owner"))
        results[suffix] = actual.json()
    return results


def test_file_metadata_versions_activity_and_sharing(rust_server):
    owner, user = account()
    reader, recipient = account()
    stranger, outsider = account()
    folder = owner.post("/api/file-folders", json={"name": "Team"}).json()
    file = create(user, "Grüezi.txt")
    old_id = uuid4()
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], file["id"]))
        db.execute(
            "INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target,current,version) SELECT %s,family,data_owner,author_id,name,mime,size,sha256,storage_target,false,2 FROM files WHERE id=%s",
            (old_id, file["id"]),
        )
        db.execute(
            "INSERT INTO events(data_owner,kind,payload) SELECT data_owner,'file.changed',%s FROM files WHERE id=%s",
            (Jsonb({"id": str(old_id)}), file["id"]),
        )
    data = compare(rust_server, owner, file["id"])
    assert len(data["/versions"]) == 2 and data["/activity"][0]["kind"] == "file.changed"
    compare(rust_server, reader, file["id"], 404)
    shared = grant(owner, file, recipient)
    compare(rust_server, reader, file["id"])
    inherited = grant(owner, folder, recipient, "folder", "editor")
    compare(rust_server, reader, file["id"])
    compare(rust_server, stranger, file["id"], 404)
    for share, kind, resource in ((shared, "file", file), (inherited, "folder", folder)):
        owner.delete(
            endpoint(kind, resource["id"]) + "/" + share["id"], params={"revision": 1}
        ).raise_for_status()
    compare(rust_server, reader, file["id"], 404)
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (file["id"],))
    compare(rust_server, owner, file["id"])
    compare(rust_server, owner, uuid4(), 404)
    assert rust_server.get("/api/files/" + str(file["id"])).status_code == 401
    assert rust_server.head("/api/files/" + str(file["id"]), headers=auth(owner)).status_code == 405
    assert rust_server.get("/api/files/bad", headers=auth(owner)).status_code == 422


@pytest.mark.parametrize(
    "purpose,capability",
    [
        ("user", "drive"),
        ("note_asset", "notes"),
        ("context", "tasks"),
        ("task_result", "artifacts"),
        ("photo_locked", "photos"),
    ],
)
def test_mobile_object_grants_precede_the_read(rust_server, purpose, capability):
    owner, user, mobile, _ = paired_mobile()
    file = create(user, purpose + ".txt")
    with connection() as db:
        db.execute("UPDATE files SET purpose=%s WHERE id=%s", (purpose, file["id"]))
    identity = mobile.get("/api/me").json()["user"]["device_id"]
    path = "/api/devices/" + identity + "/data-access"
    owner.put(path, json={"areas": [], "revision": owner.get(path).json()["revision"]}).raise_for_status()
    compare(rust_server, mobile, file["id"], 403)
    owner.put(
        path, json={"areas": [capability], "revision": owner.get(path).json()["revision"]}
    ).raise_for_status()
    compare(rust_server, mobile, file["id"], 404 if purpose in ("task_result", "photo_locked") else 200)


@pytest.mark.parametrize(
    "change", ["unchanged", "size", "hash", "family", "generation", "binding", "ambiguous", "source_contract"]
)
def test_compose_file_result_exact_version_and_provenance(published, rust_server, change):
    env, task, identity, _ = published
    owner, user, _, _, desktop, _ = env
    compare(rust_server, owner, identity)
    compare(rust_server, desktop, identity, 403)
    if change == "unchanged":
        desktop.post("/api/auth/logout").raise_for_status()
        compare(rust_server, owner, identity)
        return
    duplicate = (
        owner.post(
            "/api/tasks", json={"prompt": "Synthetic second binding", "idempotency_key": str(uuid4())}
        ).json()
        if change == "ambiguous"
        else None
    )
    with connection() as db:
        if change == "size":
            db.execute("UPDATE files SET size=size+1 WHERE id=%s", (identity,))
        elif change == "hash":
            db.execute("UPDATE files SET sha256=repeat('0',64) WHERE id=%s", (identity,))
        elif change == "family":
            db.execute("UPDATE files SET family=%s WHERE id=%s", (uuid4(), identity))
        elif change == "generation":
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
        elif change == "binding":
            db.execute("UPDATE tasks SET artifact_id=NULL WHERE id=%s", (task["id"],))
        elif change == "source_contract":
            db.execute("UPDATE tasks SET prompt='tampered' WHERE id=%s", (task["id"],))
        else:
            db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (identity, duplicate["id"]))
    compare(
        rust_server,
        owner,
        identity,
        404 if change in ("binding", "ambiguous") else 403 if change == "source_contract" else 409,
    )


def publish(user, identity, text="Synthetic published text"):
    from server import files

    with connection(user["id"]) as db:
        task = db.execute(
            "UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *", (text, identity)
        ).fetchone()
        identity = files.result_artifact(db, task, text)
        db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (identity, task["id"]))
    return identity


@pytest.mark.parametrize(
    "source_kind,change",
    [
        ("note", "unchanged"),
        ("note", "revision"),
        ("note", "blocked"),
        ("file", "unchanged"),
        ("file", "trashed"),
        ("context", "unchanged"),
        ("context", "blocked"),
        ("conversation", "unchanged"),
        ("conversation", "revision"),
    ],
)
def test_audio_result_revalidates_source_contract(audio, rust_server, source_kind, change):
    if source_kind in ("note", "context"):
        source = audio.owner.post(
            "/api/documents",
            json={"kind": "note", "title": "Source", "body": "Synthetic", "ai_allowed": True},
        ).json()
        extra = (
            {"source_ids": [source["id"]]}
            if source_kind == "context"
            else {
                "attachments": [
                    {"kind": "note", "id": source["id"], "revision": source["revision"], "mode": "reference"}
                ]
            }
        )
    elif source_kind == "file":
        source = create(audio.user)
        extra = {
            "attachments": [
                {"kind": "file", "id": str(source["id"]), "revision": source["version"], "mode": "reference"}
            ]
        }
    else:
        source = audio.owner.post(
            "/api/tasks", json={"prompt": "Synthetic context", "idempotency_key": str(uuid4())}
        ).json()
        with connection() as db:
            source["context_revision"] = db.execute(
                "UPDATE tasks SET state='completed',result='Synthetic' WHERE id=%s RETURNING context_revision",
                (source["id"],),
            ).fetchone()["context_revision"]
        extra = {
            "attachments": [
                {
                    "kind": "conversation",
                    "id": source["id"],
                    "revision": source["context_revision"],
                    "mode": "reference",
                }
            ]
        }
    task, _ = script(audio, **extra)
    file = publish(audio.user, task["id"])
    compare(rust_server, audio.owner, file)
    compare(rust_server, audio.client, file, 403)
    with connection() as db:
        if change == "revision":
            if source_kind == "conversation":
                db.execute(
                    "UPDATE tasks SET result='Changed conversation content' WHERE id=%s", (source["id"],)
                )
            else:
                db.execute("UPDATE documents SET revision=revision+1 WHERE id=%s", (source["id"],))
        elif change == "blocked":
            db.execute("UPDATE documents SET ai_override=false WHERE id=%s", (source["id"],))
        elif change == "trashed":
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
    compare(
        rust_server,
        audio.owner,
        file,
        {"unchanged": 200, "revision": 409, "blocked": 403, "trashed": 404}[change],
    )


def test_pdf_source_result_contract(ready, rust_server):
    from test_compose_pdf_jobs import create as create_pdf

    task = create_pdf(ready)
    with connection() as db:
        identity = db.execute(
            "SELECT input_id FROM compose_pdf_jobs WHERE task_id=%s", (task["id"],)
        ).fetchone()["input_id"]
    compare(rust_server, ready["owner"], identity)
    compare(rust_server, ready["client"], identity, 403)
    with connection() as db:
        db.execute("UPDATE files SET sha256=repeat('0',64) WHERE id=%s", (identity,))
    compare(rust_server, ready["owner"], identity, 403)


def test_inbox_file_copy_is_not_a_general_drive_grant(inbox_target, rust_server, monkeypatch, tmp_path):
    from test_inbox import setup
    from test_inbox_attachments import incoming
    from test_desktop_inbox import connect

    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection() as db:
        db.execute(
            "INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (inbox_target[0],),
        )
    source = incoming(owner, cfg, monkeypatch, b"Synthetic Inbox attachment")
    device, client = connect(owner, user, ["inbox", "drive"])
    copy = client.post(
        "/api/inbox/messages/" + source["reference_id"] + "/attachments/0/copy",
        json={"operation_id": str(uuid4()), "target": "reader"},
    )
    copy.raise_for_status()
    identity = copy.json()["id"]
    compare(rust_server, owner, identity)
    for suffix in SUFFIXES:
        path = "/api/files/" + identity + suffix
        expected = client.get(path)
        actual = rust_server.get(path, headers=auth(client))
        assert actual.status_code == expected.status_code == (200 if not suffix else 403), (
            actual.text,
            expected.text,
        )
        assert actual.json() == expected.json()
    stranger = create(user)
    compare(rust_server, client, stranger["id"], 403)
    owner.put(
        "/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["inbox"]}
    ).raise_for_status()
    compare(rust_server, client, identity, 403)


def test_inbox_conversation_artifact_and_malformed_context(inbox_target, rust_server):
    from test_desktop_inbox import connect

    owner, user = account()
    task = owner.post(
        "/api/inbox/chat",
        json={"area": "preferences", "operation_id": str(uuid4()), "prompt": "Explain preferences"},
    )
    task.raise_for_status()
    identity = publish(user, task.json()["id"])
    compare(rust_server, owner, identity)
    _, client = connect(owner, user, ["inbox", "drive", "tasks", "artifacts"])
    compare(rust_server, client, identity, 403)
    with connection() as db:
        db.execute(
            "UPDATE tasks SET attachments=%s WHERE id=%s",
            (Jsonb([{"kind": "inbox", "scope": {"area": "invalid"}}]), task.json()["id"]),
        )
    compare(rust_server, owner, identity, 403)


def test_native_code_result_and_project_grant(isolated_database, rust_server):
    from test_remote_mcp_contexts import code_task

    owner, user = account()
    project = owner.post(
        "/api/project-collections", json={"id": str(uuid4()), "title": "Synthetic code context"}
    ).json()
    item = owner.post(
        "/api/code-library", json={"kind": "code", "title": "Synthetic code", "project_id": project["id"]}
    ).json()
    task = code_task(owner, user, item)
    identity = publish(user, task["id"])
    compare(rust_server, owner, identity)
    with connection() as db:
        db.execute("UPDATE code_library SET archived=true WHERE id=%s", (item["id"],))
    compare(rust_server, owner, identity, 403)


def test_project_file_members_versions_and_revocation(rust_server):
    from server.files import immutable_file
    from test_project_collections import shared_project

    owner, user = account()
    reader, person = account()
    stranger, outsider = account()
    project = shared_project(user, person)
    file = immutable_file(uuid4(), project["data_owner"], user, "Project file", b"Synthetic")
    foreign = create(outsider, "Foreign family member")
    with connection() as db:
        db.execute(
            "UPDATE files SET family=%s,version=99,current=false WHERE id=%s", (file["family"], foreign["id"])
        )
    data = compare(rust_server, reader, file["id"])
    assert {p["id"] for p in data["/access"]} == {str(user["id"]), str(person["id"])}
    assert len(data["/versions"]) == 1
    compare(rust_server, stranger, file["id"], 404)
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
            (project["id"], person["id"]),
        )
    compare(rust_server, reader, file["id"], 404)


def test_share_revocation_while_access_waits(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from test_desktop_compose_pause import wait_blocked

    owner, user = account()
    reader, person = account()
    file = create(user)
    shared = grant(owner, file, person)
    headers = auth(reader)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user["id"]),))
            pending = pool.submit(
                rust_server.get, "/api/files/" + str(file["id"]) + "/access", headers=headers
            )
            wait_blocked(db.info.backend_pid, pending)
            db.execute("DELETE FROM drive_shares WHERE id=%s", (shared["id"],))
        response = pending.result(timeout=4)
    assert response.status_code == 404, response.text
    compare(rust_server, reader, file["id"], 404)


def test_speech_binary_result_is_not_subject_to_markdown_contract(audio, native_data, rust_server, monkeypatch):
    from uuid import UUID
    from server import voice
    import native_worker as task_execution

    monkeypatch.setattr(voice, "ready", lambda: True)
    monkeypatch.setattr(voice, "resources", lambda: {"ready": True})
    monkeypatch.setattr(task_execution, "respond", lambda *args: pytest.fail("No model call allowed"))
    task = audio.client.post(
        "/api/media/speak",
        json={"text": "Synthetic words", "language": "en", "idempotency_key": str(uuid4())},
    )
    task.raise_for_status()
    task_execution.speech_engines(monkeypatch)  # The worker renders with a stand-in voice engine.
    task_execution.execute(UUID(task.json()["id"]))
    done = audio.owner.get("/api/tasks/" + task.json()["id"]).json()
    assert done["state"] == "completed", done.get("error")
    result = compare(rust_server, audio.owner, done["artifact_id"])
    assert result[""]["mime"] == "audio/wav"


def test_completed_pdf_keeps_both_file_bindings(ready, rust_server, monkeypatch):
    import json
    import native_worker as task_execution
    from test_compose_pdf_jobs import create as create_pdf

    def model(item, context, check):
        check()
        assert item["kind"] == "compose_pdf" and item["_ephemeral"] and not item["tools_enabled"]
        source = json.loads(item["prompt"].split("<source_data>\n", 1)[1].split("\n</source_data>")[0])
        return json.dumps(
            {"segments": [{"id": r["id"], "parts": ["Hallo"] * len(r["parts"])} for r in source]}
        )

    monkeypatch.setattr(task_execution, "respond", model)
    task = create_pdf(ready)
    task_execution.execute(task["id"])
    with connection() as db:
        proof = db.execute(
            "SELECT input_id,output_id FROM compose_pdf_jobs WHERE task_id=%s", (task["id"],)
        ).fetchone()
    assert proof["output_id"]
    for identity in proof.values():
        result = compare(rust_server, ready["owner"], identity)
        assert result[""]["mime"] == "application/pdf" and len(result["/versions"]) == 1
