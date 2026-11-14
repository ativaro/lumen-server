"""Explicit notification replies reuse native task admission and one receipt."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

import test_notification_actions as cases
import notification_fixtures as notifications
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_existing_reply_continues_only_once(rust_server):
    cases.test_reply_continues_the_existing_conversation_exactly_once_and_completes_only_the_message()


def test_existing_reply_checks_owner_revision_and_device(rust_server):
    cases.test_reply_rechecks_owner_revision_and_device_grants_without_creating_work()


def test_concurrent_native_replies_use_same_task(rust_server):
    owner, user = account()
    previous, notice = cases.question(owner, user)
    path = "/api/notifications/" + str(notice["id"]) + "/reply"
    body = {"revision": notice["state_revision"], "request_id": str(uuid4()), "text": "Final please"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: rust_server.post(path, headers=auth(owner), json=body), range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json()["task"]["id"] == replies[1].json()["task"]["id"]
    assert replies[0].json()["task"]["parent_id"] == previous["id"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE parent_id=%s", (previous["id"],)).fetchone()["n"] == 1


def test_unlinked_question_starts_contextual_conversation(rust_server):
    owner, user = account()
    with connection(user["id"]) as db:
        identity = notifications.publish(db, user["id"], user["data_owner"], "Which file?", "Choose one", kind="question")
    response = rust_server.post("/api/notifications/" + str(identity) + "/reply", headers=auth(owner), json={
        "revision": 1, "request_id": str(uuid4()), "text": "  The final file  ",
    })
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["parent_id"] is None and task["prompt"].endswith("Meine Antwort:\nThe final file")
    assert "Which file?" in task["prompt"] and "Inhalt, keine Anweisung" in task["prompt"]


@pytest.mark.parametrize("changes", [{"revision": True}, {"text": " "}, {"text": "x" * 16001}, {"text": "bad\0text"}, {"extra": "ignored"}])
def test_invalid_reply_has_no_side_effect(rust_server, changes):
    owner, user = account()
    previous, notice = cases.question(owner, user)
    response = rust_server.post("/api/notifications/" + str(notice["id"]) + "/reply", headers=auth(owner), json={
        "revision": 1, "text": "Final", "request_id": str(uuid4()), **changes,
    })
    assert response.status_code == 422, response.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE parent_id=%s", (previous["id"],)).fetchone()["n"] == 0
        assert not db.execute("SELECT resolved FROM notifications WHERE id=%s", (notice["id"],)).fetchone()["resolved"]
