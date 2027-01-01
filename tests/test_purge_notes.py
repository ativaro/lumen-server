"""Deleting notes for good (`rust/src/purge/notes.rs`): emptied for ever, nothing of others with them."""
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import connection
from gateway_app import app
from photo_fixtures import set_role, shared_library
from purge_search import leftovers
from test_auth import account

URL = "/api/trash/notes"
WORDS = ("zebratitle", "zebrawords", "zebrafolder")


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def note(client, title="zebratitle", body="zebrawords", **fields):
    response = client.post("/api/documents", json=dict(title=title, body=body, **fields))
    assert response.status_code == 200, response.text
    return response.json()


def trashed(client, made):
    client.delete("/api/documents/" + made["id"], params={"revision": made["revision"]}).raise_for_status()
    return made["id"]


def bin_of(client):
    return sorted(row["id"] for row in client.get("/api/notes/trash").json())


def shown(client, **target):
    result = client.post(URL, json=target or dict(all=True))
    assert result.status_code == 200, result.text
    return result.json()


def gone(client, review, status=200):
    result = client.post(URL, json=dict(ids=[i["id"] for i in review["items"]], confirmation=review["confirmation"]))
    assert result.status_code == status, result.text
    return result


def stored(identity):
    with connection() as db:
        return db.execute("SELECT * FROM documents WHERE id=%s", (identity,)).fetchone()


def test_nothing_of_the_note_stays_readable_and_nothing_brings_it_back():
    owner, user = account()
    device = owner.post("/api/devices", json=dict(name="Synthetic notebook", capabilities=["notes"])).json()
    bridge = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task = native_worker.running_task(user, tools_enabled=True)
    made = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="zebratitle", body="zebrawords", collection="zebrafolder"))
    identity = made["id"]
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=identity))
    tool_dispatch.invoke(task, "lumen_notes_search", dict(query="zebratitle"))
    tool_dispatch.invoke(task, "lumen_notes_propose_edit", dict(id=identity, revision=1, title="zebratitle", body="zebrawords proposed",
                                                                  reason="zebrawords reason", manual_review=True))
    assert owner.post("/api/tasks", json=dict(prompt="Synthetic question", context_ids=[identity],
                                              idempotency_key=str(uuid4()))).status_code == 200
    owner.patch("/api/documents/" + identity, json=dict(title="zebratitle two", body="zebrawords two", revision=1)).raise_for_status()
    other = note(owner, "Other", "Stays", collection="Kept")
    trashed(owner, dict(id=identity, revision=2))
    before = stored(identity)
    # A step that was made keeps what takes it back.
    with connection() as db:
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,step,undo,result,asked,state)
                      VALUES(%s,%s,%s,'tool','notes','zebratitle',%s,%s,%s,false,'done')""",
                   (uuid4(), user["id"], task["id"], Jsonb(dict(tool="lumen_notes_create", arguments=dict(title="zebratitle"))),
                    Jsonb(dict(op="note", target=identity, before=dict(body="zebrawords"))),
                    Jsonb(dict(id=identity, title="zebratitle"))))
    assert {"documents.title", "note_versions.body", "assistant_tool_calls.arguments",
            "assistant_tool_calls.result", "proposals.body", "acts.undo"} <= leftovers(*WORDS)

    review = shown(owner)
    assert [item["name"] for item in review["items"]] == ["zebratitle two"] and review["stays"] == []
    late = trashed(owner, note(owner, "Late", "Late"))
    assert gone(owner, review).json() == dict(deleted=1)
    assert leftovers(*WORDS) == set()
    row = stored(identity)
    assert (row["title"], row["body"], row["note_path"], row["revision"], row["deleted"]) == (
        "—", "", None, before["revision"], True) and row["purged"]
    assert bin_of(owner) == [late] and stored(other["id"])["body"] == "Stays"
    gone(owner, review, 409)
    for body in (dict(revision=row["revision"]), dict(revision=row["revision"], version=1)):
        assert owner.post(f"/api/notes/{identity}/restore", json=body).status_code == 409
    assert owner.patch("/api/documents/" + identity, json=dict(title="zebratitle", body="zebrawords", revision=row["revision"])).status_code >= 400
    # A device with an older copy: its late save is refused, its own deletion is confirmed.
    for revision, deleted in [(1, False), (row["revision"], False), (0, False)]:
        late_save = bridge.post("/bridge/notes/" + identity, json=dict(revision=revision, title="zebratitle", body="zebrawords", deleted=deleted))
        assert late_save.status_code == 409 and "endgültig" in late_save.text, late_save.text
    again = bridge.post("/bridge/notes/" + identity, json=dict(revision=1, title="zebratitle", body="zebrawords", deleted=True))
    assert again.status_code == 200 and again.json()["applied"] is True and again.json()["note"]["deleted"] is True
    assert bridge.get("/bridge/notes/" + identity).json()["title"] == "—"
    assert leftovers(*WORDS) == set()


@pytest.mark.parametrize("again", [False, True], ids=["restored", "restored and trashed again"])
def test_a_note_taken_back_since_it_was_shown_stays(again):
    owner, _ = account()
    made = note(owner)
    trashed(owner, made)
    review = shown(owner)
    back = owner.post(f"/api/notes/{made['id']}/restore", json=dict(revision=2))
    assert back.status_code == 200, back.text
    if again:
        trashed(owner, back.json())
    gone(owner, review, 409)
    assert (stored(made["id"])["body"], stored(made["id"])["purged"]) == ("zebrawords", None)


def test_an_attachment_goes_only_when_no_other_note_or_version_names_it():
    import hashlib
    owner, user = account()
    device = owner.post("/api/devices", json=dict(name="Synthetic notebook", capabilities=["notes"])).json()
    bridge = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    sums = {}
    for name in ("alone", "shared", "remembered", "transcribed"):
        content = f"synthetic {name}".encode()
        sums[name] = hashlib.sha256(content).hexdigest()
        response = bridge.post("/bridge/notes/assets/" + sums[name], content=content)
        assert response.status_code == 200, response.text
    asset = lambda name: dict(path=f"attachments/{sums[name]}.txt", sha256=sums[name])

    def push(identity, revision, body, *names):
        result = bridge.post("/bridge/notes/" + identity, json=dict(revision=revision, title="With files", body=body, assets=[asset(n) for n in names]))
        assert result.status_code == 200 and result.json()["applied"], result.text
        return result.json()["note"]

    first, second = str(uuid4()), str(uuid4())
    # A finished transcription names its audio file as history only (migration 516) and blocks nothing.
    push(first, 0, "x", "alone", "shared", "remembered", "transcribed")
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        task = native_worker.running_task(user)
        assert db.execute("UPDATE tasks SET media_file=(SELECT id FROM files WHERE sha256=%s),kind='transcription',state='completed' WHERE id=%s",
                          (sums["transcribed"], task["id"])).rowcount == 1
    # The other note names one now and one only in an earlier version.
    push(second, 0, "y", "shared", "remembered")
    push(second, 1, "z", "shared")
    trashed(owner, dict(id=first, revision=1))
    gone(owner, shown(owner))
    with connection() as db:
        left = {row["sha256"] for row in db.execute("SELECT sha256 FROM files WHERE purpose='note_asset'")}
        assert left == {sums["shared"], sums["remembered"]}
        assert db.execute("SELECT count(*) n FROM storage_gc").fetchone()["n"] == 2


def test_a_project_note_is_deleted_by_managers_alone():
    owner, _ = account()
    editor, who_edits = account()
    reader, who_reads = account()
    stranger, _ = account()
    project = shared_library(owner, who_edits, role="editor")
    set_role(owner, project, who_reads, "reader")
    mine = note(owner)
    with connection() as db:
        db.execute("UPDATE documents SET data_owner=%s WHERE id=%s", (project, mine["id"]))
    trashed(owner, mine)
    for client in (editor, reader):
        review = shown(client)
        assert review["items"] == [] and "wem es gehört" in review["stays"][0]["reason"], review
        assert client.post(URL, json=dict(ids=[mine["id"]], confirmation="x" * 43)).status_code == 409
    assert stranger.post(URL, json=dict(ids=[mine["id"]])).status_code == 409
    assert stored(mine["id"])["purged"] is None
    # The database too lets nobody else drop versions.
    with connection() as db:
        db.execute("SET ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id',%s,false)", (str(who_edits["id"]),))
        assert db.execute("DELETE FROM note_versions WHERE document_id=%s", (mine["id"],)).rowcount == 0
        db.execute("RESET ROLE")
    gone(owner, shown(owner))
    assert stored(mine["id"])["purged"]


def test_an_approved_task_of_a_system_stays_and_says_why():
    owner, user = account()
    mine = note(owner, "Restart", "## nas\n", collection="Infrastruktur")
    plain = note(owner, "Plain", "Plain")
    with connection() as db:
        system = uuid4()
        db.execute("SET session_replication_role=replica")
        db.execute("""INSERT INTO infrastructure_systems(id,user_id,name,kind,collection,ssh) VALUES(%s,%s,'nas','server','Infrastruktur','{}')""",
                   (system, user["id"]))
        db.execute("""INSERT INTO infrastructure_guides(id,user_id,system_id,note_id,revision,hash,commands)
                      VALUES(%s,%s,%s,%s,1,%s,'[]')""", (uuid4(), user["id"], system, mine["id"], "0" * 64))
    # A note whose section no longer names the system is not shown as approved: nothing she could withdraw.
    stale = note(owner, "Renamed", "## old-name\n", collection="Infrastruktur")
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        db.execute("""INSERT INTO infrastructure_guides(id,user_id,system_id,note_id,revision,hash,commands)
                      VALUES(%s,%s,%s,%s,1,%s,'[]')""", (uuid4(), user["id"], system, stale["id"], "0" * 64))
    trashed(owner, stale)
    trashed(owner, mine)
    trashed(owner, plain)
    review = shown(owner)
    assert sorted(item["id"] for item in review["items"]) == sorted([plain["id"], stale["id"]])
    assert review["stays"][0]["id"] == mine["id"] and "Infrastruktur" in review["stays"][0]["reason"]
    gone(owner, review)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM infrastructure_guides").fetchone()["n"] == 1
    assert stored(mine["id"])["purged"] is None
    # Taken back, the note goes.
    with connection() as db:
        db.execute("DELETE FROM infrastructure_guides")
    gone(owner, shown(owner))
    assert stored(mine["id"])["purged"]


def test_the_note_of_a_system_stays_and_says_why():
    owner, user = account()
    mine = note(owner, "nas", "What was done", collection="Infrastruktur")
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        db.execute("""INSERT INTO infrastructure_systems(id,user_id,name,kind,collection,ssh,note_id)
                      VALUES(%s,%s,'nas','server','Infrastruktur','{}',%s)""", (uuid4(), user["id"], mine["id"]))
    trashed(owner, mine)
    review = shown(owner)
    assert review["items"] == [] and "System" in review["stays"][0]["reason"], review
