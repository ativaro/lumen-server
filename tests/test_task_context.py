from uuid import uuid4
import pytest
from test_auth import account
from database import connection
from native_worker import execute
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
    # A reference names the note, whichever version it has by now; a copy is the text that was confirmed.
    assert submit({**ref, "mode": "copy"}).status_code == 409
    later = submit(ref).json()
    assert later["attachments"][0]["revision"] == changed["revision"]
    calls = []

    def respond(task, context, check, progress):
        calls.append(context)
        return 'Done'

    monkeypatch.setattr("native_worker.respond", respond)
    execute(referenced["id"])
    assert a.get("/api/tasks/" + referenced["id"]).json()["state"] == "completed"
    assert "Content has not been read" in calls[0] and "Original 日本語" not in calls[0]
    a.delete("/api/documents/" + doc["id"], params={"revision": changed["revision"]})
    execute(later["id"])
    assert a.get("/api/tasks/" + later["id"]).json()["state"] == "failed" and len(calls) == 1
    execute(copied["id"])
    assert a.get("/api/tasks/" + copied["id"]).json()["state"] == "completed"
    assert "Original 日本語" in calls[1] and "Different" not in calls[1]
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




@pytest.fixture
def parent_context(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    monkeypatch.setattr(
        "native_worker.respond",
        lambda task, context, check, progress: 'Parent ready',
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


