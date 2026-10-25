"""Real API/RLS/event integration for explicit Drive folder triggers; no model or browser."""

import copy
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from server.code_block_v3 import validate
from server.code_block_triggers import tick
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_code_block_v3 import node, plan
from test_code_runtime_v3 import entry
from test_code_triggers_v3 import due, enable, test_saved


@pytest.fixture
def bounded_database(isolated_database):
    from psycopg import sql

    with connection() as db:
        name = db.execute("SELECT current_database() AS name").fetchone()["name"]
        db.execute(sql.SQL("ALTER DATABASE {} SET statement_timeout='5s'").format(sql.Identifier(name)))


def source(folder, sample=None):
    return dict(
        kind="file",
        ref=None
        if sample is None
        else dict(kind="file", id=sample["id"], revision=sample["version"], mode="reference"),
        trigger=dict(kind="folder", folder_id=folder["id"], revision=folder["revision"]),
    )


def test_folder_trigger_contract_is_explicit_and_preserves_unbound_drafts():
    folder = dict(id=str(uuid4()), revision=1)
    value = plan(source(folder))
    assert validate(value) == value
    unbound = plan(source(dict(id="", revision=0)))
    assert validate(unbound) == unbound
    from server.code_blocks import capabilities

    contract = capabilities()
    assert contract["triggers"]["folder"] == dict(kind="folder", folder_id="", revision=0)
    assert "folder" not in contract["source_kinds"]
    for patch in (
        {"folder_id": "/etc/passwd"},
        {"folder_id": None},
        {"revision": True},
        {"revision": "1"},
        {"revision": -1},
        {"path": "/tmp/files"},
        {"recursive": "yes"},
        {"event": "unknown"},
    ):
        bad = copy.deepcopy(value)
        config = json.loads(bad["nodes"][0]["config"])
        config["trigger"].update(patch)
        bad["nodes"][0]["config"] = json.dumps(config)
        with pytest.raises(ValueError):
            validate(bad)
    wrong = source(folder)
    wrong["kind"] = "text"
    with pytest.raises(ValueError):
        validate(plan(wrong))
    wrong = source(folder, dict(id=str(uuid4()), version=1))
    wrong["ref"]["kind"] = "note"
    with pytest.raises(ValueError):
        validate(plan(wrong))


def folder(client, name, parent=None):
    response = client.post("/api/file-folders", json=dict(name=name, parent_id=parent))
    assert response.status_code == 200, response.text
    return response.json()


def upload(client, target, name="test.txt", text=b"Explicit sample", **extra):
    response = client.post(
        "/api/files", data=dict(folder=target["id"], **extra), files={"file": (name, text, "text/plain")}
    )
    assert response.status_code == 200, response.text
    return response.json()


def prepared(*,project_source=False):
    client, user = account()
    target = folder(client, "Watched")
    if project_source:
        _,owner=account()
        project=uuid4()
        with connection() as db:
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Selected source project')",(project,owner['id']))
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,user['id']))
            db.execute('UPDATE file_folders SET data_owner=%s WHERE id=%s',(DataOwner(owner['id'],project),target['id']))
    sample = upload(client, target)
    item = entry(client, plan(source(target, sample), node("save_note", "From folder")))
    return client, user, target, sample, item


def revoke_project_source(user,target):
    with connection() as db:
        owner=db.execute('SELECT data_owner FROM file_folders WHERE id=%s',(target['id'],)).fetchone()['data_owner']
        assert owner.project_id is not None and owner.user_id!=user['id']
        removed=db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s RETURNING role',
                           (owner.project_id,user['id'])).fetchone()
        assert removed['role']=='editor'


def poll(item, now=None, count=3):
    now = now or datetime.now(timezone.utc)
    for i in range(count):
        due(item, now + timedelta(seconds=i))
        tick(now + timedelta(seconds=i))


def live_runs(user, item):
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT * FROM code_block_runs WHERE entry_id=%s AND NOT testing ORDER BY created,id",
            (item["id"],),
        ).fetchall()


@pytest.mark.usefixtures("bounded_database")
def test_new_and_replaced_heads_start_once_and_preserve_explicit_plan():
    client, user, target, sample, item = prepared()
    assert enable(client, item).status_code == 409
    test_saved(client, item)
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='From folder'").fetchone()
    assert enable(client, item).status_code == 200
    status = client.get("/api/code-library/" + item["id"] + "/block-trigger").json()
    assert status["observed"]["event_id"] > 0
    poll(item)
    assert not live_runs(user, item), "Existing files must not run at activation"
    created = upload(client, target, "new.txt", b"Brand new file")
    poll(item)
    runs = live_runs(user, item)
    assert len(runs) == 1 and runs[0]["state"] == "completed"
    event = runs[0]["value"]["event"]["observed"]
    assert event["id"] == created["id"] and event["family"] == created["family"]
    assert event["revision"] == created["version"] and event["folder_id"] == target["id"]
    with connection(user["id"]) as db:
        assert (
            db.execute("SELECT body FROM documents WHERE title='From folder'").fetchone()["body"]
            == "Brand new file"
        )
    changed = upload(client, target, "new.txt", b"Replacement head", replaces=created["id"])
    assert changed["family"] == created["family"]
    assert changed["version"] == created["version"] + 1 and changed["id"] != created["id"]
    poll(item)
    poll(item)
    runs = live_runs(user, item)
    assert len(runs) == 2
    assert len({r["idempotency_key"] for r in runs}) == 2
    original = json.loads(client.get("/api/code-library/" + item["id"]).json()["definition"]["flow"])
    assert json.loads(original["nodes"][0]["config"])["ref"]["id"] == sample["id"]
    # Replaying the old durable cursor cannot duplicate the accepted event.
    from psycopg.types.json import Jsonb

    with connection(user["id"]) as db:
        db.execute(
            "UPDATE code_block_triggers SET observed=%s WHERE entry_id=%s",
            (Jsonb(status["observed"]), item["id"]),
        )
    poll(item)
    assert len(live_runs(user, item)) == 2
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='From folder'").fetchone()["n"] == 2


@pytest.mark.usefixtures("bounded_database")
def test_other_folders_subfolders_and_accounts_cannot_feed_the_trigger():
    client, user, target, sample, item = prepared()
    other = folder(client, "Other")
    nested = folder(client, "Nested", target["id"])
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    upload(client, other, "other.txt")
    upload(client, nested, "nested.txt")
    foreign, person = account()
    their = folder(foreign, "Watched")
    foreign_file = upload(foreign, their, "foreign.txt")
    poll(item)
    assert not live_runs(user, item)
    # A foreign folder is structurally valid but cannot become an authorized test/trigger.
    forbidden = entry(client, plan(source(their, foreign_file), node("notify")))
    attempt = client.post(
        "/api/code-library/" + forbidden["id"] + "/block-runs",
        json=dict(revision=forbidden["revision"], testing=True, idempotency_key=uuid4().hex),
    )
    assert attempt.status_code in (403, 404), attempt.text
    assert enable(client, forbidden).status_code in (403, 404, 409)
    changed = upload(client, target, "right.txt", b"Only the approved folder")
    poll(item)
    runs = live_runs(user, item)
    assert len(runs) == 1
    assert runs[0]["value"]["event"]["observed"]["id"] == changed["id"]


@pytest.mark.usefixtures("bounded_database")
def test_empty_folder_and_wrong_test_source_never_claim_success_or_activate():
    client, user = account()
    target = folder(client, "Empty")
    item = entry(client, plan(source(target), node("notify")))
    response = client.post(
        "/api/code-library/" + item["id"] + "/block-runs",
        json=dict(revision=item["revision"], testing=True, idempotency_key=uuid4().hex),
    )
    assert response.status_code == 422, response.text
    assert enable(client, item).status_code in (409, 422)
    other = folder(client, "Elsewhere")
    wrong = upload(client, other)
    item = entry(client, plan(source(target, wrong), node("notify")))
    response = client.post(
        "/api/code-library/" + item["id"] + "/block-runs",
        json=dict(revision=item["revision"], testing=True, idempotency_key=uuid4().hex),
    )
    assert response.status_code == 409, response.text
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM code_block_runs").fetchone()
        assert not db.execute("SELECT 1 FROM tasks").fetchone()
        assert not db.execute("SELECT 1 FROM code_block_triggers WHERE enabled").fetchone()


@pytest.mark.usefixtures("bounded_database")
def test_move_out_and_revoked_folder_fence_pending_results():
    client, user, target, sample, item = prepared(project_source=True)
    other = folder(client, "Elsewhere")
    with connection() as db:
        db.execute('UPDATE file_folders SET data_owner=(SELECT data_owner FROM file_folders WHERE id=%s) WHERE id=%s',
                   (target['id'],other['id']))
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    created = upload(client, target, "leave.txt", b"Must never be saved")
    poll(item, count=1)
    run = live_runs(user, item)[0]
    assert run["cursor"] == 1
    moved = client.patch(
        "/api/files/" + created["id"],
        json=dict(name=created["name"], folder_id=other["id"], revision=created["revision"], trashed=False),
    )
    assert moved.status_code == 200, moved.text
    poll(item)
    run = live_runs(user, item)[0]
    assert run["state"] == "failed"
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='From folder'").fetchone()
    # Revoke only the selected project source; the automation's own account stays active.
    revoke_project_source(user,target)
    poll(item)
    status = client.get("/api/code-library/" + item["id"] + "/block-trigger").json()
    assert not status["enabled"] and status["error"]
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM documents WHERE author_id=%s AND title='From folder'", (user["id"],)
        ).fetchone()


@pytest.mark.usefixtures("bounded_database")
def test_multiple_events_keep_each_current_head_and_coalesce_superseded_versions():
    client, user, target, sample, item = prepared()
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    first = upload(client, target, "fast.txt", b"Overwritten before poll")
    latest = upload(client, target, "fast.txt", b"Only this head", replaces=first["id"])
    second = upload(client, target, "second.txt", b"Independent event")
    poll(item, count=6)
    runs = live_runs(user, item)
    assert len(runs) == 2 and all(r["state"] == "completed" for r in runs)
    assert {r["value"]["event"]["observed"]["id"] for r in runs} == {latest["id"], second["id"]}
    with connection(user["id"]) as db:
        assert {
            r["body"] for r in db.execute("SELECT body FROM documents WHERE title='From folder'").fetchall()
        } == {"Only this head", "Independent event"}


@pytest.mark.usefixtures("bounded_database")
def test_move_into_folder_is_real_metadata_event_and_pause_skips_old_backlog():
    client, user, target, sample, item = prepared()
    other = folder(client, "Outside")
    incoming = upload(client, other, "incoming.txt", b"Newly available")
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    moved = client.patch(
        "/api/files/" + incoming["id"],
        json=dict(
            name=incoming["name"], folder_id=target["id"], revision=incoming["revision"], trashed=False
        ),
    )
    assert moved.status_code == 200, moved.text
    poll(item)
    runs = live_runs(user, item)
    assert len(runs) == 1
    observed = runs[0]["value"]["event"]["observed"]
    assert observed["id"] == incoming["id"] and observed["revision"] == incoming["version"]
    assert observed["file_revision"] == moved.json()["revision"]
    assert enable(client, item, False).status_code == 200
    upload(client, target, "paused.txt", b"Old pause backlog")
    assert enable(client, item).status_code == 200
    poll(item)
    assert len(live_runs(user, item)) == 1
    upload(client, target, "after.txt", b"After explicit activation")
    poll(item)
    assert len(live_runs(user, item)) == 2


@pytest.mark.usefixtures("bounded_database")
@pytest.mark.parametrize("change", ["rename", "replace", "trash", "folder_revision", "membership"])
def test_changed_or_revoked_event_is_fenced_before_pending_result(change):
    client, user, target, sample, item = prepared(project_source=change=='membership')
    test_saved(client, item)
    base = "/api/code-library/" + item["id"] + "/block-trigger"
    before = client.get(base).json()
    stale = client.patch(
        base, json=dict(revision=item["revision"], trigger_revision=before["revision"] + 1, enabled=True)
    )
    assert stale.status_code == 409 and not client.get(base).json()["enabled"]
    assert enable(client, item).status_code == 200
    file = upload(client, target, "pending.txt", b"Never publish after mutation")
    poll(item, count=1)
    assert live_runs(user, item)[0]["cursor"] == 1
    if change in ("rename", "trash"):
        response = client.patch(
            "/api/files/" + file["id"],
            json=dict(
                name="renamed.txt" if change == "rename" else file["name"],
                folder_id=target["id"],
                revision=file["revision"],
                trashed=change == "trash",
            ),
        )
        assert response.status_code == 200, response.text
    elif change == "replace":
        upload(client, target, file["name"], b"Later version", replaces=file["id"])
    elif change == "folder_revision":
        response = client.patch(
            "/api/file-folders/" + target["id"],
            json=dict(name="Renamed folder", parent_id=None, revision=target["revision"], trashed=False),
        )
        assert response.status_code == 200, response.text
    else:
        revoke_project_source(user,target)
    poll(item)
    runs = live_runs(user, item)
    assert len(runs) == 1 and runs[0]["state"] == "failed"
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM documents WHERE author_id=%s AND title='From folder'", (user["id"],)
        ).fetchone()
    if change in ("folder_revision", "membership"):
        status = client.get(base).json()
        assert not status["enabled"] and status["error"]


@pytest.mark.usefixtures("bounded_database")
def test_bounded_event_pages_and_interleaved_a_b_a_never_lose_or_duplicate_a_file():
    from server.content import event
    from server.code_block_triggers import FOLDER_EVENT_PAGE

    client, user, target, sample, item = prepared()
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    base = "/api/code-library/" + item["id"] + "/block-trigger"
    baseline = client.get(base).json()["observed"]["event_id"]
    # Unrelated committed events fill exactly one page, without new files.
    with connection(user["id"]) as db:
        for _ in range(FOLDER_EVENT_PAGE):
            event(db, DataOwner(user['id']), "folder.changed", {"id": target["id"]})
        boundary = db.execute("SELECT max(id) AS n FROM events").fetchone()["n"]
    a = upload(client, target, "A.txt", b"A current content")
    b = upload(client, target, "B.txt", b"B current content")
    renamed = client.patch(
        "/api/files/" + a["id"],
        json=dict(name="A renamed.txt", folder_id=target["id"], revision=a["revision"], trashed=False),
    )
    assert renamed.status_code == 200, renamed.text
    poll(item, count=1)
    assert not live_runs(user, item)
    cursor = client.get(base).json()["observed"]["event_id"]
    assert baseline < cursor == boundary, "A bounded empty page must stop at its own last event"
    poll(item, count=7)
    runs = live_runs(user, item)
    assert len(runs) == 2 and all(r["state"] == "completed" for r in runs)
    assert {r["value"]["event"]["observed"]["id"] for r in runs} == {a["id"], b["id"]}
    assert (
        next(r for r in runs if r["value"]["event"]["observed"]["id"] == a["id"])["value"]["event"][
            "observed"
        ]["file_revision"]
        == renamed.json()["revision"]
    )
    poll(item)
    assert len(live_runs(user, item)) == 2


@pytest.mark.usefixtures("bounded_database")
def test_concurrent_ticks_create_one_run_and_one_result():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, user, target, sample, item = prepared()
    test_saved(client, item)
    assert enable(client, item).status_code == 200
    upload(client, target, "concurrent.txt", b"Exactly once")
    now = datetime.now(timezone.utc)
    due(item, now)
    barrier = Barrier(2)

    def compete():
        barrier.wait(timeout=3)
        tick(now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(compete) for _ in range(2)]
        for task in futures:
            task.result(timeout=8)
    poll(item)
    assert len(live_runs(user, item)) == 1
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='From folder'").fetchone()["n"] == 1
