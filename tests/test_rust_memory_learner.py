"""The private learning worker rechecks the exact source and consent snapshot."""

import pytest
from fastapi import HTTPException

from server.db import connection
from server.native_learning import backend
from test_auth import account
from test_memory_learner import completed
from rust_tool_fixture import drive_tools as drive_tools


def enable(owner):
    old = owner.get("/api/memory/preferences").json()
    response = owner.put("/api/memory/preferences", json={**old, "enabled": True, "learn": True})
    response.raise_for_status()
    return response.json()


def test_native_preparation_is_once_and_consent_bound(drive_tools):
    owner, user = account()
    task = completed(owner, user, "Keep replies concise.")
    assert backend(task, "prepare", {}) is None
    settings = enable(owner)
    prepared = backend(task, "prepare", {})
    assert prepared["proof"]["settings"] == settings
    assert prepared["candidates"] == [] and prepared["context"] == {}
    assert backend(task, "prepare", {}) is None
    assert backend(task, "check", prepared["proof"]) == {"active": True}
    owner.put("/api/memory/preferences", json={**settings, "learn": False}).raise_for_status()
    with pytest.raises(HTTPException) as refused:
        backend(task, "check", prepared["proof"])
    assert refused.value.status_code == 409
    backend(task, "finish", "failed")
    with connection(user["id"]) as db:
        assert (
            db.execute("SELECT memory_learning FROM tasks WHERE id=%s", (task["id"],)).fetchone()[
                "memory_learning"
            ]
            == "failed"
        )


@pytest.mark.parametrize("mutation", ["edit", "unconfirm", "delete"])
def test_native_learning_snapshot_does_not_survive_changed_source(drive_tools, mutation):
    owner, user = account()
    enable(owner)
    memory = owner.post(
        "/api/documents", json=dict(kind="memory", title="Preference", body="Concise", confirmed=True)
    ).json()
    task = completed(owner, user, "Keep replies concise.")
    prepared = backend(task, "prepare", {})
    assert prepared["proof"]["sources"] == [dict(id=memory["id"], revision=1)]
    if mutation == "delete":
        owner.delete("/api/documents/" + memory["id"], params={"revision": 1}).raise_for_status()
    else:
        owner.patch(
            "/api/documents/" + memory["id"],
            json=dict(
                revision=1,
                title="Preference",
                body="Changed" if mutation == "edit" else "Concise",
                confirmed=mutation != "unconfirm",
            ),
        ).raise_for_status()
    with pytest.raises(HTTPException) as refused:
        backend(task, "check", prepared["proof"])
    assert refused.value.status_code == 409


def item(title, *, path="", text=None, evidence="concise"):
    return dict(
        title=title,
        text=text or title,
        evidence=evidence,
        path=path,
        kind="preference",
        scope="global",
        correction=bool(path),
        confirmed=False,
        source_answer="",
    )


def test_native_store_is_atomic_once_and_supports_own_successive_revisions(drive_tools):
    owner, user = account()
    settings = enable(owner)
    owner.put("/api/memory/preferences", json={**settings, "automatic": True}).raise_for_status()
    task = completed(owner, user, "Please keep replies concise.")
    prepared = backend(task, "prepare", {})
    assert "rows" not in prepared
    assert backend(task, "store", dict(proof=prepared["proof"], items=[item("Short replies")])) == {
        "saved": 1,
        "pending": 0,
    }
    with pytest.raises(HTTPException) as replay:
        backend(task, "store", dict(proof=prepared["proof"], items=[item("Short replies")]))
    assert replay.value.status_code == 409
    memory = owner.get("/api/documents", params={"kind": "memory"}).json()[0]
    task = completed(owner, user, "Please keep replies concise.")
    prepared = backend(task, "prepare", {})
    assert backend(
        task,
        "store",
        dict(
            proof=prepared["proof"],
            items=[
                item("Short replies", path=memory["id"], text="First correction"),
                item("Short replies", path=memory["id"], text="Final correction"),
            ],
        ),
    ) == {"saved": 2, "pending": 0}
    saved = owner.get("/api/documents/" + memory["id"]).json()
    assert saved["revision"] == 3 and saved["body"] == "Final correction"
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM proposals WHERE task_id=%s AND state='applied' AND applied_automatically",
                (task["id"],),
            ).fetchone()["n"]
            == 2
        )


@pytest.mark.parametrize("failure", ["evidence", "revocation", "source"])
def test_native_store_does_not_leave_partial_proposals(drive_tools, failure):
    owner, user = account()
    settings = enable(owner)
    memory = owner.post(
        "/api/documents", json=dict(kind="memory", title="Old", body="Known", confirmed=True)
    ).json()
    task = completed(owner, user, "Please keep replies concise.")
    prepared = backend(task, "prepare", {})
    items = (
        [item("Valid"), item("Invalid", evidence="not said")] if failure == "evidence" else [item("Valid")]
    )
    if failure == "revocation":
        owner.put("/api/memory/preferences", json={**settings, "learn": False}).raise_for_status()
    if failure == "source":
        owner.delete("/api/documents/" + memory["id"], params={"revision": 1}).raise_for_status()
    with pytest.raises(HTTPException) as refused:
        backend(task, "store", dict(proof=prepared["proof"], items=items))
    assert refused.value.status_code == (422 if failure == "evidence" else 409)
    assert owner.get("/api/tasks/" + str(task["id"]) + "/proposals").json() == []


def test_learning_rechecks_sources_of_the_previous_answer(drive_tools):
    from psycopg.types.json import Jsonb

    owner, user = account()
    enable(owner)
    note = owner.post(
        "/api/documents", json=dict(title="Advice", body="Original advice", ai_allowed=True)
    ).json()
    previous = completed(owner, user, "Read this advice")
    task = completed(owner, user, "That worked. Thank you.")
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE tasks SET context_sources=%s WHERE id=%s",
            (Jsonb([dict(id=note["id"], revision=1)]), previous["id"]),
        )
        db.execute(
            "UPDATE tasks SET parent_id=%s,conversation_id=%s WHERE id=%s",
            (previous["id"], previous["id"], task["id"]),
        )
    prepared = backend(task, "prepare", {})
    assert prepared["proof"]["previous"]["id"] == str(previous["id"])
    owner.patch(
        "/api/documents/" + note["id"],
        json=dict(revision=1, title="Advice", body="Changed advice", ai_allowed=True),
    ).raise_for_status()
    with pytest.raises(HTTPException) as changed:
        backend(task, "check", prepared["proof"])
    assert changed.value.status_code == 409


@pytest.mark.parametrize("termination", ["dismissed", "cancelled", "inactive"])
def test_learning_terminal_bookkeeping_survives_revocation(drive_tools, termination):
    owner, user = account()
    enable(owner)
    task = completed(owner, user, "Keep replies concise.")
    assert backend(task, "prepare", {}) is not None
    with connection() as db:
        if termination == "inactive":
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        elif termination == "dismissed":
            db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (task["id"],))
        else:
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
    assert backend(task, "finish", "failed") == {"ok": True}
    with connection() as db:
        assert (
            db.execute("SELECT memory_learning FROM tasks WHERE id=%s", (task["id"],)).fetchone()[
                "memory_learning"
            ]
            == "failed"
        )


def test_learning_finish_does_not_settle_a_new_generation(drive_tools):
    owner, user = account()
    enable(owner)
    task = completed(owner, user, "Keep replies concise.")
    assert backend(task, "prepare", {}) is not None
    with connection() as db:
        db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
    assert backend(task, "finish", "failed") == {"ok": True}
    with connection() as db:
        assert (
            db.execute("SELECT memory_learning FROM tasks WHERE id=%s", (task["id"],)).fetchone()[
                "memory_learning"
            ]
            == "running"
        )
