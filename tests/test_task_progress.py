"""Reading a running answer never carries authority from a previous read."""
from hashlib import sha256

import pytest

from database import connection
from test_account_sync import share
from test_auth import account
from test_chat import group, ok, show
from test_chat_lumen import asks, people  # noqa: F401
from test_mobile_context_picker import grants
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server
from test_task_lists import stored

START = "Grüezi 🌍"
TEXT = START + " – weiter"


def piece(client, identity, before, result, state="running", offset=None):
    path = f"/api/tasks/{identity}"
    full = ok(client.get(path))
    assert full["result"] == before + result and full["state"] == state
    size = len(before.encode()) if offset is None else offset
    tail = ok(client.get(f"{path}?progress={size}"))
    assert tail == dict(id=identity, state=state, prefix=sha256(before.encode()).hexdigest(), result=result)


def refused(client, identity):
    path = f"/api/tasks/{identity}"
    full = client.get(path)
    assert full.status_code in (401, 403, 404)
    for offset in (0, 1):
        tail = client.get(f"{path}?progress={offset}")
        assert tail.status_code == full.status_code and tail.json() == full.json()


@pytest.mark.parametrize("state", ["running", "completed", "cancelled", "failed", "interrupted", "waiting_approval"])
def test_progress_keeps_the_actual_state_and_never_shows_a_card_as_text(state):
    client, user = account()
    identity = stored(user, "Question", "1 second", state, result=TEXT)
    if state == "waiting_approval":
        with connection() as db:
            db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,asked,state)
                          VALUES(gen_random_uuid(),%s,%s,'note','notes','Notiz','{}',true,'proposed')""",
                       (user["id"], identity))
        assert ok(client.get(f"/api/tasks/{identity}"))["waiting"] == 1
    piece(client, identity, START, " – weiter", state)


@pytest.mark.parametrize("offset", [0, len(START.encode()) - 1, len(TEXT.encode()) + 1])
def test_progress_starts_over_at_a_broken_or_missing_boundary(offset):
    client, user = account()
    identity = stored(user, "Question", "1 second", "running", result=TEXT)
    piece(client, identity, "", TEXT, offset=offset)


def test_progress_proves_the_current_prefix_even_after_replacement():
    client, user = account()
    identity = stored(user, "Question", "1 second", "running", result="Alt.")
    piece(client, identity, "Alt.", "")
    with connection() as db:
        db.execute("UPDATE tasks SET result='Neu. Weiter.' WHERE id=%s", (identity,))
    piece(client, identity, "Neu.", " Weiter.")


def test_progress_does_not_outlive_a_conversation():
    client, user = account()
    identity = stored(user, "Question", "1 second", result=TEXT)
    piece(client, identity, START, " – weiter", "completed")
    with connection() as db:
        db.execute("UPDATE tasks SET conversation_deleted=true WHERE id=%s", (identity,))
    refused(client, identity)


def test_progress_rechecks_shared_project_membership():
    _, user = account()
    reader, person = account()
    destination = share(user, person)
    identity = stored(user, "Question", "1 second", "running", result=TEXT, data_owner=destination)
    piece(reader, identity, START, " – weiter")
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
                   (destination.project_id, person["id"]))
    refused(reader, identity)


def test_progress_rechecks_the_device():
    owner, user, mobile, device = paired_mobile()
    grants(owner, device, ["tasks"])
    identity = stored(user, "Question", "1 second", "running", result=TEXT)
    piece(mobile, identity, START, " – weiter")
    grants(owner, device, ["notes"])
    refused(mobile, identity)


def test_progress_is_private_even_in_a_shared_chat(people):
    owner, other, _ = people
    room = group(owner, other)
    ok(asks(owner, room, "@Lumen Wann?"))
    identity = show(owner, room)["runs"][0]["task"]
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',result=%s WHERE id=%s", (TEXT, identity))
    refused(other.client, identity)
    piece(owner.client, identity, START, " – weiter")
