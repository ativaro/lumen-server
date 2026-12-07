"""The notes search also finds Lumen projects and project tasks (`rust/src/memory_retrieval.rs`): by the words of
project name, project text, task title and task note, in front of the notes; only what the same caller may read with
the project tools, and only for a destination of the person's own."""
from uuid import uuid4

import native_worker
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_account_sync import share
from test_auth import account
from test_mobile_context_picker import grants
from test_mobile_scopes import paired_mobile
from test_project_checklist import edit, task as project_task
from test_project_sync import paired
from test_projects import collection
from test_taskexec import note, submit
from test_taskexec_tools import call, receipts, run, value
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)


def project(client, title, notes=""):
    made = collection(client, title)
    if notes:
        reply = client.put(f"/api/project-collections/{made['id']}", json=dict(revision=made["revision"], title=title, notes=notes))
        assert reply.status_code == 200, reply.text
    return made["id"]


def todo(client, parent, title, **changes):
    item = project_task(client, parent, title)
    if changes:
        reply = edit(client, parent, item, **changes)
        assert reply.status_code == 200, reply.text
        item = reply.json()
    return item


def hits(rows):
    return [row for row in rows if row.get("kind") in ("project", "project_task")]


def search(task, query, **more):
    return invoke(task, "lumen_notes_search", dict(query=query, **more))


def test_the_search_finds_projects_and_tasks_by_their_words(drive_tools):
    owner, user = account()
    house = project(owner, "Gartenhaus Wiesengrund", "Der Brunnen wird im April geprueft.")
    counter = todo(owner, house, "Zaehlerstand 4711 notieren")
    key = todo(owner, house, "Uebergabe", notes="Den Schluessel hat die Nachbarin Kranich. " + "Weiter. " * 60,
               done=True, due="2027-03-01")
    gone = todo(owner, house, "Zaehlerstand verworfen")
    reply = owner.patch(f"/api/project-collections/{house}/tasks/{gone['id']}/archive", json=dict(revision=gone["revision"], archived=True))
    assert reply.status_code == 200, reply.text
    memo = note(owner, "Wiesengrund Merkzettel", "Zaehlerstand siehe Projekt.", ai_allowed=True)
    task = running(owner, user)

    # A word only in a task title: the hit carries the IDs its reading tool takes.
    found = search(task, "4711")
    assert found == [dict(kind="project_task", id=counter["id"], project_id=house, project="Gartenhaus Wiesengrund",
                          title="Zaehlerstand 4711 notieren", done=False, due=None, notes="")]
    assert invoke(task, "lumen_project_task_read", dict(project_id=found[0]["project_id"], item_id=found[0]["id"]))["title"] == counter["title"]
    # Only in a task note: done tasks count, and no more than 200 characters of the note come along.
    (found,) = search(task, "Kranich")
    assert found["id"] == key["id"] and found["done"] is True and found["due"] == "2027-03-01"
    assert found["notes"] == key["notes"][:200] and len(key["notes"]) > 200
    # Only in the project text.
    (found,) = search(task, "Brunnen")
    assert found == dict(kind="project", id=house, title="Gartenhaus Wiesengrund", notes="Der Brunnen wird im April geprueft.")
    assert invoke(task, "lumen_project_read", dict(project_id=found["id"]))["project"]["notes"] == found["notes"]
    # The name of the project: the project first, then its tasks, in front of the notes. The trash is never among them.
    rows = search(task, "Wiesengrund")
    assert rows[0]["id"] == house and {row["id"] for row in rows[1:3]} == {counter["id"], key["id"]}
    assert [row["id"] for row in rows[3:]] == [memo["id"]] and rows[3]["revision"] == 1
    assert not [row for row in search(task, "verworfen") if row["id"] == gone["id"]]
    # Without a word, and on later pages (the offset counts notes only), the answer is as before.
    for query in ("", "  "):
        assert [row["id"] for row in search(task, query)] == [memo["id"]]
    assert search(task, "Wiesengrund", offset=1) == []
    # The memory list stays what it is.
    preferences = owner.get("/api/memory/preferences").json()
    assert owner.put("/api/memory/preferences", json={**preferences, "enabled": True}).status_code == 200
    assert invoke(running(owner, user), "lumen_memory_list", dict(query="Wiesengrund")) == []


def test_equal_tasks_of_two_projects_both_appear_and_ten_hits_are_the_most(drive_tools):
    owner, user = account()
    first, second = project(owner, "Haushalt"), project(owner, "Haushalt")
    same = {todo(owner, parent, "Luftfilter tauschen")["id"] for parent in (first, second)}
    task = running(owner, user)
    assert {row["id"] for row in search(task, "Luftfilter")} == same
    for number in range(11):
        todo(owner, first, f"Dichtung {number} pruefen")
    memo = note(owner, "Dichtung", "Masse der Dichtung.", ai_allowed=True)
    rows = search(task, "Dichtung")
    assert len(hits(rows)) == 10 and [row["id"] for row in rows[10:]] == [memo["id"]]


def test_only_projects_the_person_may_read_appear(drive_tools):
    owner, user = account()
    other, person = account()
    mine = project(owner, "Bootsschuppen", "Persenning liegt oben.")
    item = todo(owner, mine, "Persenning flicken")
    todo(other, project(other, "Fremder Schuppen"), "Persenning kaufen")
    task, theirs = running(owner, user), running(other, person)
    assert {row["id"] for row in search(task, "Persenning")} == {mine, item["id"]}
    assert mine not in {row["id"] for row in search(theirs, "Persenning")} and len(search(theirs, "Persenning")) == 1
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (mine, person["id"]))
    assert {mine, item["id"]} <= {row["id"] for row in search(theirs, "Persenning")}
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s", (mine,))
    assert len(search(theirs, "Persenning")) == 1


def test_a_device_needs_the_projects_right_and_a_shared_destination_gets_no_project_hits(drive_tools):
    from native_tool import _run

    owner, user = account()
    _, member = account()
    parent = project(owner, "Waldlaube")
    memo = note(owner, "Waldlaube", "Holz bestellt.", ai_allowed=True)

    def found(rows):
        return {row["id"] for row in rows}

    # The token of a paired computer, and a run that is bound to it.
    for rights, expected in ((["memory", "tasks"], {memo["id"]}), (["memory", "tasks", "projects"], {memo["id"], parent})):
        _, device = paired(owner, rights)
        asked = dict(device=device["id"], name="lumen_notes_search", arguments=dict(query="Waldlaube"))
        assert found(_run("lumen_notes_search", asked)) == expected, rights
        assert found(search(running(owner, user, device=device["id"]), "Waldlaube")) == expected, rights
    # A phone: its own area of the project tools.
    phone_owner, phone_user, _, phone = paired_mobile()
    laube = project(phone_owner, "Waldlaube")
    grants(phone_owner, phone, ["tasks", "notes"])
    run_of_phone = native_worker.running_task(phone_user, device=phone, tools_enabled=True)
    assert search(run_of_phone, "Waldlaube") == []
    grants(phone_owner, phone, ["tasks", "notes", "projects"])
    assert found(search(run_of_phone, "Waldlaube")) == {laube}
    # A conversation others read: its notes as before, nothing of the person's projects.
    shared = share(user, member)
    task = running(owner, user, destination=shared)
    with connection() as db:
        db.execute("UPDATE documents SET data_owner=%s WHERE id=%s", (shared, memo["id"]))
    assert found(search(task, "Waldlaube")) == {memo["id"]}
    assert parent in found(search(running(owner, user), "Waldlaube"))


def test_a_mixed_result_has_a_completed_receipt(monkeypatch, isolated_database, rust_server):
    client, user = account()
    parent = project(client, "Seehof")
    item = todo(client, parent, "Seehof Steg streichen")
    memo = note(client, "Seehof", "Farbe liegt im Keller.", ai_allowed=True)
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["found"] = value(call(native, "lumen_notes_search", {"query": "Seehof"}, 2))
        seen["read"] = value(call(native, "lumen_project_task_read", {"project_id": parent, "item_id": item["id"]}, 3))
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    found = [row["id"] for row in seen["found"]]
    assert set(found[:2]) == {parent, item["id"]} and found[2:] == [memo["id"]]
    assert seen["read"]["title"] == item["title"]
    rows = receipts(identity)
    assert [(row["name"], row["state"]) for row in rows] == [("lumen_notes_search", "completed"), ("lumen_project_task_read", "completed")]
    # Only the note is a bound source; the project hits are none.
    assert rows[0]["sources"] == [memo["id"]] and rows[0]["source_revisions"] == {memo["id"]: 1, "own:read": True}
