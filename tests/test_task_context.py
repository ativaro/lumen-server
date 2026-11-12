from uuid import uuid4
import pytest
from psycopg.errors import LockNotAvailable
from test_auth import account
from server import jobs
from server.db import connection
from server.task_execution import execute
def test_reference_revision_and_snapshot_semantics_are_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, user = account()
    b, other = account()
    doc = a.post(
        "/api/documents",
        json=dict( title="Source", body="Original 日本語", ai_allowed=True),
    ).json()
    ref = dict(id=doc["id"], kind="note", revision=1, mode="reference")
    assert (
        a.post("/api/context/preview", json=ref).json()["text"]
        == "Original 日本語"
    )
    assert (
        b.post("/api/context/preview", json=ref).status_code
        == 404
    )

    def submit(attachment):
        return a.post(
            "/api/tasks",
            json=dict(

                prompt="Use selected context",
                idempotency_key=str(uuid4()),
                attachments=[attachment],
            ),
        )

    referenced = submit(ref).json()
    copied = submit({**ref, "mode": "copy"}).json()
    assert "text" not in referenced["attachments"][0]
    assert copied["attachments"][0]["text"] == "Original 日本語"
    changed = a.patch(
        "/api/documents/" + doc["id"], json=dict(revision=1, title="Changed", body="Different")
    ).json()
    assert submit(ref).status_code == 409
    calls = []

    def respond(task, context, check, progress):
        calls.append(context)
        return '{"action":"answer","text":"Done"}'

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setattr("server.task_execution.respond", respond)
    execute(referenced["id"])
    assert a.get("/api/tasks/" + referenced["id"]).json()["state"] == "failed" and not calls
    a.delete("/api/documents/" + doc["id"], params={"revision": changed["revision"]})
    execute(copied["id"])
    assert a.get("/api/tasks/" + copied["id"]).json()["state"] == "completed"
    assert "Original 日本語" in calls[0] and "Different" not in calls[0]
    file = a.post(
        "/api/files",
        files={"file": ("context.txt", b"text bytes", "text/plain")},
    ).json()
    preview = a.post(
        "/api/context/preview",
        json=dict(id=file["id"], kind="file", revision=1),
    )
    assert preview.status_code == 200 and preview.json()["text"] == "text bytes"
    # A new digest forces a fresh integrity check; a verified cached copy stays valid.
    with connection(user["id"]) as db:
        db.execute("UPDATE files SET sha256=%s WHERE id=%s", ("0" * 64, file["id"]))
    assert (
        a.post(
            "/api/context/preview",
                json=dict(id=file["id"], kind="file", revision=1),
        ).status_code
        == 409
    )
    assert (
        a.post(
            "/api/context/preview",
                json=dict(id="../../etc/passwd", kind="file", revision=1),
        ).status_code
        == 422
    )


def test_selected_file_context_across_devices_offline_copy_and_revocation(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from server.app import app

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Context desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    content = "Explicit context 日本語 — 120 CHF"
    file = owner.post(
        "/api/files",
        files={
            "file": ("selected.txt", content.encode(), "text/plain"),
        },
    ).json()
    tasks = []
    for mode in ("reference", "copy"):
        ref = dict(id=file["id"], kind="file", revision=1, mode=mode)
        preview = owner.post("/api/context/preview", json=ref).json()
        assert preview["text"] == content
        task = owner.post(
            "/api/tasks",
            json=dict(

                prompt="Use only this selected text",
                target=device["id"],
                attachments=[ref],
                idempotency_key=str(uuid4()),
            ),
        ).json()
        tasks.append(task)
    (tmp_path / "files" / file["id"]).unlink()  # Offline source, not a path-based access grant.
    from collections import OrderedDict
    from server import resource_text
    monkeypatch.setattr(resource_text, "_cache", OrderedDict())
    monkeypatch.setattr(resource_text, "_cache_bytes", 0)

    def claim(task):
        return native.post(
            "/bridge/tasks/" + task["id"] + "/claim",
            json={
                "generation": task["generation"],
                "revision": task["revision"],
            },
        )

    assert claim(tasks[0]).status_code == 404
    owner.put(
        "/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks", "desktop"]}
    ).raise_for_status()
    assert claim(tasks[1]).status_code == 403
    owner.put(
        "/api/devices/" + device["id"] + "/permissions",
        json={"capabilities": ["tasks", "desktop", "artifacts"]},
    ).raise_for_status()
    copied = claim(tasks[1])
    assert copied.status_code == 200 and content in copied.json()["context"]
    assert claim(tasks[1]).status_code == 409


@pytest.fixture
def parent_context(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setattr(
        "server.task_execution.respond",
        lambda task, context, check, progress: '{"action":"answer","text":"Parent ready"}',
    )
    response = owner.post("/api/tasks", json=dict(prompt="Parent", idempotency_key=str(uuid4())))
    response.raise_for_status()
    execute(response.json()["id"])
    parent = owner.get("/api/tasks/" + response.json()["id"]).json()
    assert parent["state"] == "completed"
    source = owner.post(
        "/api/documents", json=dict(title="Selected context", body="Original context", ai_allowed=True)
    )
    source.raise_for_status()
    ref = dict(id=source.json()["id"], kind="note", revision=1, mode="reference")
    return owner, user, parent, ref


def task_publication_snapshot(user):
    with connection() as db:
        return {
            "tasks": db.execute(
                "SELECT * FROM tasks WHERE actor_id=%s ORDER BY id", (user["id"],)
            ).fetchall(),
            "outbox": db.execute(
                "SELECT o.* FROM outbox o JOIN tasks t ON t.id=o.task_id WHERE t.actor_id=%s ORDER BY o.task_id",
                (user["id"],),
            ).fetchall(),
            "events": db.execute(
                "SELECT * FROM events WHERE data_owner=%s ORDER BY id", (user["data_owner"],)
            ).fetchall(),
        }


@pytest.mark.parametrize("source_error", [False, True], ids=["valid-source", "stale-source"])
def test_prepare_retains_submit_advisories_before_parent_lock(
    parent_context, monkeypatch, record_property, source_error
):
    owner, user, parent, ref = parent_context
    original_prepare = jobs.prepare
    calls = []

    def checked_prepare(db, refs, **kwargs):
        calls.append(1)
        record_property("parent_id", parent["id"])
        record_property("submit_backend_pid", db.info.backend_pid)
        with connection() as probe:
            record_property("probe_backend_pid", probe.info.backend_pid)
            assert probe.info.backend_pid != db.info.backend_pid
            for name, identity in (("task-user", user["id"]), ("task-owner", user["data_owner"])):
                acquired = probe.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired",
                    (name + ":" + str(identity),),
                ).fetchone()["acquired"]
                record_property(name + "_held", not acquired)
                assert not acquired, name + " must be held before source preparation"
            try:
                row = probe.execute(
                    "SELECT id FROM tasks WHERE id=%s FOR UPDATE NOWAIT", (parent["id"],)
                ).fetchone()
            except LockNotAvailable:
                pytest.fail("Parent row is already locked during source preparation")
            assert str(row["id"]) == parent["id"]
        return original_prepare(db, refs, **kwargs)

    monkeypatch.setattr(jobs, "prepare", checked_prepare)
    before = task_publication_snapshot(user)
    response = owner.post(
        "/api/tasks",
        json=dict(
            prompt="Follow up with selected context",
            parent_id=parent["id"],
            attachments=[{**ref, "revision": 2 if source_error else 1}],
            idempotency_key=str(uuid4()),
        ),
    )
    after = task_publication_snapshot(user)
    assert calls == [1]
    if source_error:
        assert response.status_code == 409
        assert after == before
    else:
        assert response.status_code == 200, response.text
        child = response.json()
        assert child["parent_id"] == parent["id"]
        assert child["attachments"][0]["id"] == ref["id"]
        assert len(after["tasks"]) == len(before["tasks"]) + 1
        assert len(after["outbox"]) == len(before["outbox"]) + 1
        assert len(after["events"]) == len(before["events"]) + 1
        assert after["events"][-1]["kind"] == "task.created"


def test_parent_replay_preserves_confirmed_copy_without_preparing_again(parent_context, monkeypatch):
    owner, user, parent, ref = parent_context
    payload = dict(
        prompt="Copy selected context",
        parent_id=parent["id"],
        attachments=[{**ref, "mode": "copy"}],
        idempotency_key=str(uuid4()),
    )
    first = owner.post("/api/tasks", json=payload)
    first.raise_for_status()
    assert first.json()["attachments"][0]["text"] == "Original context"
    owner.delete("/api/documents/" + ref["id"], params={"revision": 1}).raise_for_status()
    before = task_publication_snapshot(user)

    def unexpected_prepare(*args, **kwargs):
        pytest.fail("An identical replay must not prepare its deleted copy source again")

    monkeypatch.setattr(jobs, "prepare", unexpected_prepare)
    replay = owner.post("/api/tasks", json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["request_hash"] == first.json()["request_hash"]
    assert replay.json()["attachments"] == first.json()["attachments"]
    assert task_publication_snapshot(user) == before
