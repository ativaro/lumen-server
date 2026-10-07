from uuid import uuid4
from test_auth import account
from server.worker import execute


def test_reference_revision_and_snapshot_semantics_are_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, user = account()
    b, other = account()
    workspace = str(user["workspace_id"])
    doc = a.post(
        "/api/documents",
        json=dict(workspace_id=workspace, title="Source", body="Original 日本語", ai_allowed=True),
    ).json()
    ref = dict(id=doc["id"], kind="note", revision=1, mode="reference")
    assert (
        a.post("/api/context/preview", params={"workspace": workspace}, json=ref).json()["text"]
        == "Original 日本語"
    )
    assert (
        b.post("/api/context/preview", params={"workspace": str(other["workspace_id"])}, json=ref).status_code
        == 404
    )

    def submit(attachment):
        return a.post(
            "/api/tasks",
            json=dict(
                workspace_id=workspace,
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

    monkeypatch.setattr("server.worker.respond", respond)
    execute(referenced["id"])
    assert a.get("/api/tasks/" + referenced["id"]).json()["state"] == "failed" and not calls
    a.delete("/api/documents/" + doc["id"], params={"revision": changed["revision"]})
    execute(copied["id"])
    assert a.get("/api/tasks/" + copied["id"]).json()["state"] == "completed"
    assert "Original 日本語" in calls[0] and "Different" not in calls[0]
    file = a.post(
        "/api/files",
        data={"workspace": workspace},
        files={"file": ("context.txt", b"text bytes", "text/plain")},
    ).json()
    preview = a.post(
        "/api/context/preview",
        params={"workspace": workspace},
        json=dict(id=file["id"], kind="file", revision=1),
    )
    assert preview.status_code == 200 and preview.json()["text"] == "text bytes"
    (tmp_path / "files" / file["id"]).write_bytes(b"tampered")
    assert (
        a.post(
            "/api/context/preview",
            params={"workspace": workspace},
            json=dict(id=file["id"], kind="file", revision=1),
        ).status_code
        == 409
    )
    assert (
        a.post(
            "/api/context/preview",
            params={"workspace": workspace},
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
    workspace = str(user["workspace_id"])
    content = "Explicit context 日本語 — 120 CHF"
    file = owner.post(
        "/api/files",
        data={"workspace": workspace},
        files={
            "file": ("selected.txt", content.encode(), "text/plain"),
        },
    ).json()
    tasks = []
    for mode in ("reference", "copy"):
        ref = dict(id=file["id"], kind="file", revision=1, mode=mode)
        preview = owner.post("/api/context/preview", params={"workspace": workspace}, json=ref).json()
        assert preview["text"] == content
        task = owner.post(
            "/api/tasks",
            json=dict(
                workspace_id=workspace,
                prompt="Use only this selected text",
                target=device["id"],
                attachments=[ref],
                idempotency_key=str(uuid4()),
            ),
        ).json()
        tasks.append(task)
    (tmp_path / "files" / file["id"]).unlink()  # Offline source, not a path-based access grant.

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
