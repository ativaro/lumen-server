from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from test_auth import account
from server.db import connection


def proposal(owner, user, document=None):
    task = owner.post(
        "/api/tasks",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            prompt="Test",
            kind="summary",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    body = dict(title="New title", body="Mehrsprachiges Wissen · 日本語 · عربي")
    if document:
        body.update(document_id=document["id"], document_revision=document["revision"])
    response = owner.post("/api/tasks/" + task["id"] + "/proposals", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_exact_note_revision_and_double_approval():
    a, user = account()
    b, _ = account()
    doc = a.post(
        "/api/documents",
        json=dict(
            workspace_id=str(user["workspace_id"]), title="Original", body="Original body", ai_allowed=True
        ),
    ).json()
    change = proposal(a, user, doc)
    assert a.get("/api/documents/" + doc["id"]).json()["body"] == "Original body"
    url = "/api/proposals/" + change["id"] + "/approve"
    assert b.post(url, json={}).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: a.post(url, json={}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert a.get("/api/documents/" + doc["id"]).json()["revision"] == 2
    old = proposal(a, user, a.get("/api/documents/" + doc["id"]).json())
    a.patch("/api/documents/" + doc["id"], json=dict(revision=2, title="Manual", body="Must survive"))
    assert a.post("/api/proposals/" + old["id"] + "/approve", json={}).status_code == 409
    assert a.get("/api/documents/" + doc["id"]).json()["body"] == "Must survive"


def test_memory_requires_user_approval_and_expired_revoked_changes_fail():
    a, user = account()
    for reason in ("expired", "revoked", "approved"):
        change = proposal(a, user)
        url = "/api/proposals/" + change["id"]
        if reason == "expired":
            with connection() as db:
                db.execute(
                    "UPDATE proposals SET expires=now()-interval '1 second' WHERE id=%s", (change["id"],)
                )
        elif reason == "revoked":
            assert a.delete(url).status_code == 200
        result = a.post(url + "/approve", json={})
        assert result.status_code == (200 if reason == "approved" else 409)
        if reason == "approved":
            assert result.json()["kind"] == "memory" and result.json()["confirmed"]
            assert result.json()["source_task"] == change["task_id"]
    assert (
        len(a.get("/api/documents", params={"workspace": str(user["workspace_id"]), "kind": "memory"}).json())
        == 1
    )
