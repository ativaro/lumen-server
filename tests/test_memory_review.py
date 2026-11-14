from uuid import uuid4

from test_auth import account
from test_memory_sync import paired
from database import connection


def imported(owner, title="Synthetic preference"):
    device, _ = paired(owner, ["memory_sync"])
    identity = str(uuid4())
    result = device.post("/bridge/memories/" + identity, json=dict(
        operation_id=str(uuid4()), revision=0, title=title, body="Prefer concise answers",
        metadata=dict(kind="preference", automatic=True, evidence="concise"),
    ))
    result.raise_for_status()
    return result.json()["memory"], device


def consent(client, rows, confirmed=True):
    return client.post("/api/memory/permissions", json=dict(
        confirmed=confirmed, items=[dict(id=r["id"], revision=r["revision"]) for r in rows],
    ))




def test_permission_only_edit_preserves_automatic_but_text_edit_protects_manual():
    owner, _ = account()
    entry, _ = imported(owner)
    def edit(row, **changes):
        response = owner.patch("/api/documents/" + row["id"], json=dict(
            title=row["title"], body=row["body"], revision=row["revision"], confirmed=True, **changes,
        ))
        response.raise_for_status()
        return response.json()
    approved = edit(entry)
    assert approved["memory_meta"]["automatic"]
    changed = owner.patch("/api/documents/" + entry["id"], json=dict(
        title=entry["title"], body="Manual text", revision=approved["revision"], confirmed=True,
    )).json()
    assert not changed["memory_meta"]["automatic"]


def test_sync_content_change_requires_new_review_and_forgetting_cannot_be_approved():
    owner, _ = account()
    row, device = imported(owner)
    consent(owner, [row]).raise_for_status()
    updated = device.post("/bridge/memories/" + row["id"], json=dict(
        operation_id=str(uuid4()), revision=2, title=row["title"], body="Now detailed answers",
    )).json()["memory"]
    assert not updated["confirmed"]
    assert owner.get("/api/memory/review").json()["pending"] == 1
    assert consent(owner, [row]).status_code == 409
    consent(owner, [updated]).raise_for_status()
    owner.delete("/api/documents/" + row["id"], params=dict(revision=4)).raise_for_status()
    assert owner.get("/api/memory/review").json()["pending"] == 0
    assert consent(owner, [dict(updated, revision=5)]).status_code == 409


