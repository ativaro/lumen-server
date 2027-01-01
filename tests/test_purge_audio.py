"""Deleting Audio Studio's trash for good (`rust/src/purge/audio.rs`)."""
from uuid import uuid4

import pytest

import native_worker
import tool_dispatch
from database import connection
from purge_search import leftovers
from test_auth import account
from test_chat_links import group, inbox_target, links, ok, people, post, ref  # noqa: F401
from test_mobile_audio import wav

URL = "/api/trash/audio"


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def record(owner, title, text="spoken", **fields):
    result = owner.post("/api/media/records", json=dict(title=title, mode="meeting", text=text, id=str(uuid4()), **fields))
    assert result.status_code == 200, result.text
    return result.json()


def bin_(owner, row, archived=True):
    result = owner.patch(f"/api/media/records/{row['id']}/archive",
                         json=dict(revision=row["revision"], archived=archived))
    assert result.status_code == 200, result.text
    return result.json()


def shown(client, **target):
    result = client.post(URL, json=target or dict(all=True))
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(review):
    return dict(ids=[item["id"] for item in review["items"]], confirmation=review["confirmation"])


def versions(identity):
    with connection() as db:
        return db.execute("SELECT count(*) n FROM files WHERE name LIKE %s", (f"Lumen Audio-{identity}-%",)).fetchone()["n"]


def test_every_saved_version_goes_the_recording_stays_and_nothing_readable_remains():
    owner, user = account()
    sound = owner.post("/api/files", files={"file": ("Private.wav", wav(), "audio/wav")}).json()
    title, words = "Quarterly-" + uuid4().hex, "Words-" + uuid4().hex
    row = record(owner, title, words, recording=sound["id"])
    edited = owner.put(f"/api/media/records/{row['id']}", json=dict(
        title=title, mode="meeting", text=words + " again", recording=sound["id"], revision=row["revision"])).json()
    gone = bin_(owner, edited)
    # Out and back in: revisions without a version of their own.
    gone = bin_(owner, bin_(owner, gone, False))
    kept = record(owner, "kept")
    assert versions(row["id"]) == 2
    with connection() as db:
        keys = [r["k"] for r in db.execute("SELECT coalesce(storage_key,id::text) k FROM files WHERE name LIKE %s",
                                           (f"Lumen Audio-{row['id']}-%",)).fetchall()]
    review = shown(owner)
    assert review["items"] == [dict(id=row["id"], name=title)] and review["stays"] == []
    assert owner.post(URL, json=confirmed(review)).json() == dict(deleted=1)
    assert versions(row["id"]) == 0 and versions(kept["id"]) == 1
    assert owner.get("/api/files/" + sound["id"]).status_code == 200
    assert native_worker.collect_deleted() >= 2
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_objects WHERE key=ANY(%s)", (keys,)).fetchone()["n"] == 0
    assert leftovers(title) == set() and leftovers(words) == set()
    # A late save brings nothing back.
    late = owner.put(f"/api/media/records/{row['id']}", json=dict(title=title, mode="meeting", text=words, revision=gone["revision"]))
    assert late.status_code == 404, late.text
    assert owner.get("/api/media/records/" + row["id"]).status_code == 404
    assert owner.post(URL, json=confirmed(review)).status_code == 409


def test_only_her_own_and_only_what_was_shown_and_unchanged():
    owner, _ = account()
    stranger, _ = account()
    one = bin_(owner, record(owner, "one"))
    two = bin_(owner, record(owner, "two"))
    live = record(owner, "live")
    review = shown(owner)
    assert stranger.post(URL, json=confirmed(review)).status_code == 409
    assert stranger.post(URL, json=dict(ids=[one["id"]])).status_code == 409
    assert stranger.post(URL, json=dict(all=True)).status_code == 409
    assert owner.post(URL, json=dict(ids=[live["id"]])).status_code == 409
    assert owner.post(URL, json=confirmed(review), headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    late = bin_(owner, record(owner, "late"))
    # Taken back and binned again is another state.
    bin_(owner, bin_(owner, two, False))
    assert owner.post(URL, json=confirmed(review)).status_code == 409
    assert owner.post(URL, json=confirmed(shown(owner, ids=[one["id"], two["id"]]))).status_code == 200
    assert [r["id"] for r in owner.get("/api/media/records?archived=true").json()] == [late["id"]]
    assert owner.get("/api/media/records/" + live["id"]).status_code == 200


def test_a_chat_link_to_a_deleted_record_neither_blocks_nor_breaks_the_chat(inbox_target, people):  # noqa: F811
    anna, ben, _ = people
    chat = group(anna, ben)
    row = record(anna.client, "Linked-" + uuid4().hex)
    ok(post(anna, chat, ref("recording", row), text="hear"))
    bin_(anna.client, row)
    assert anna.client.post(URL, json=confirmed(shown(anna.client))).status_code == 200
    assert [link.get("kind") for link in links(anna, chat)] == [None]
    assert row["title"] not in str(links(anna, chat))


def test_receipts_of_runs_lose_the_title():
    owner, user = account()
    title = "Receipted-" + uuid4().hex
    row = record(owner, title)
    row = bin_(owner, row)
    task = native_worker.running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_trash_list", {})
    assert "assistant_tool_calls.result" in leftovers(title)
    assert owner.post(URL, json=confirmed(shown(owner))).status_code == 200
    assert leftovers(title) == set()
