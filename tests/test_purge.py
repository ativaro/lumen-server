"""Deleting for good (`rust/src/purge`, `drive_edit/trash.rs`): the person's own act on exactly what was shown.
It cannot be undone."""
import json
import re
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import native_worker
import tool_dispatch
from database import connection
from gateway_app import app
from photo_fixtures import private_owner, project_folder, set_role, shared_library
from test_auth import account
from test_bookmarks import page, saved
from test_desktop_seat import app_session, bearer, pair
from test_mobile_scopes import paired_mobile
from test_photos import upload
from test_project_sync import paired
from test_rust_api import auth, rust_server as rust_server
from test_drive_sharing import grant
from test_rust_drive_edit import discard

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/trash/bookmarks"
DRIVE = "/api/drive/trash"


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def binned(client, *names):
    tiles = saved(client, *[dict(url=f"https://{name}.example", name=name) for name in names])
    saved(client, *[dict(id=tile["id"], trashed=True) for tile in tiles])
    return [tile["id"] for tile in tiles]


def trash(client):
    return sorted(tile["id"] for tile in page(client)["trash"])


def shown(client, **target):
    result = client.post(URL, json=target or dict(all=True))
    assert result.status_code == 200, result.text
    return result.json()


def confirmed(review):
    return dict(ids=[item["id"] for item in review["items"]], confirmation=review["confirmation"])


def test_only_what_was_shown_is_deleted_and_only_once():
    owner, _ = account()
    kept, = saved(owner, dict(url="https://stays.example"))
    one, two = binned(owner, "one", "two")
    review = shown(owner)
    assert sorted(item["id"] for item in review["items"]) == sorted([one, two]) and review["stays"] == []
    assert trash(owner) == sorted([one, two])
    late, = binned(owner, "late")
    result = owner.post(URL, json=confirmed(review))
    assert result.status_code == 200 and result.json() == dict(deleted=2), result.text
    assert trash(owner) == [late] and [tile["id"] for tile in page(owner)["tiles"]] == [kept["id"]]
    # The same call again finds nothing of what it names.
    assert owner.post(URL, json=confirmed(review)).status_code == 409
    assert trash(owner) == [late]
    # One by name, and not what lies on the page.
    assert owner.post(URL, json=dict(ids=[kept["id"]])).status_code == 409
    assert owner.post(URL, json=confirmed(shown(owner, ids=[late]))).status_code == 200
    assert trash(owner) == [] and owner.post(URL, json=dict(all=True)).status_code == 409


@pytest.mark.parametrize("change", ["restored", "restored and trashed again", "renamed"])
def test_a_changed_or_restored_entry_is_not_deleted(change):
    owner, _ = account()
    one, two = binned(owner, "one", "two")
    review = shown(owner)
    if change == "renamed":
        with connection() as db:
            db.execute("UPDATE bookmarks SET name='new' WHERE id=%s", (one,))
    else:
        saved(owner, dict(id=one, trashed=False))
        if change != "restored":
            saved(owner, dict(id=one, trashed=True))
    assert owner.post(URL, json=confirmed(review)).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM bookmarks WHERE id=ANY(%s::uuid[])", ([one, two],)).fetchone()["n"] == 2


def test_foreign_accounts_forged_confirmations_and_missing_csrf_delete_nothing():
    owner, _ = account()
    stranger, _ = account()
    mine = binned(owner, "one", "two")
    theirs = binned(stranger, "theirs")
    review = shown(owner)
    good = confirmed(review)
    for client, body, status in [
        (stranger, good, 409),
        (stranger, dict(ids=mine), 409),
        (owner, dict(ids=mine + theirs), 409),
        (owner, {**good, "confirmation": "A" * 43}, 409),
        (owner, {**good, "confirmation": ""}, 409),
        # The signature of another account for its own entry; her own for a smaller set.
        (owner, {**good, "confirmation": shown(stranger)["confirmation"]}, 409),
        (owner, {**good, "ids": good["ids"][:1]}, 409),
        # A confirmation deletes only what it names.
        (owner, dict(all=True, confirmation=review["confirmation"]), 422),
        (owner, dict(ids=[]), 422),
        (owner, dict(ids=mine[:1] * 2), 422),
        (owner, dict(), 422),
    ]:
        result = client.post(URL, json=body)
        assert result.status_code == status, (body, result.status_code, result.text)
    assert owner.post(URL, json=good, headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    assert owner.post(URL, json=good, headers={"X-Lumen-CSRF": ""}).status_code == 403
    assert owner.post(URL, json=good, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert trash(owner) == sorted(mine) and trash(stranger) == theirs
    assert owner.post(URL, json=good).status_code == 200


def test_a_kind_without_its_way_is_refused_plainly():
    owner, _ = account()
    for kind in ("nothing", "documents"):
        result = owner.post("/api/trash/" + kind, json=dict(all=True))
        assert result.status_code == 404 and result.json()["detail"] == "Hier lässt sich noch nicht endgültig löschen.", (
            kind, result.status_code, result.text)


def test_the_phone_may_with_the_apps_right_and_no_program_may(rust_server):
    owner, _, phone, device = paired_mobile()
    rights = "/api/devices/" + device + "/data-access"

    def grant(*areas):
        owner.put(rights, json={"areas": list(areas), "revision": owner.get(rights).json()["revision"]}).raise_for_status()

    binned(owner, "one")
    grant("notes")
    assert phone.post(URL, json=dict(all=True)).status_code == 403
    assert phone.post(DRIVE, json=dict(all=True)).status_code == 403
    grant("tasks", "drive")
    assert phone.post(URL, json=confirmed(shown(phone))).status_code == 200
    discard(owner, owner.post("/api/files", files={"file": ("phone.txt", b"phone")}).json())
    seen = phone.post(DRIVE, json=dict(all=True))
    assert seen.status_code == 200, seen.text
    assert phone.post(DRIVE, json=dict(all=True, confirmation=seen.json()["confirmation"])).status_code == 200
    assert trash(owner) == []

    mine = binned(owner, "two")
    discard(owner, owner.post("/api/files", files={"file": ("gone.txt", b"gone")}).json())
    desktop = pair(owner)
    helper, _ = paired(owner, ["drive", "photos", "tasks"])
    good = confirmed(shown(owner))
    review = owner.post(DRIVE, json=dict(all=True)).json()
    for headers in [
        dict(helper.headers),
        {"Authorization": "Bearer " + desktop["token"]},
        {"Authorization": "Bearer " + desktop["seat_token"]},
    ]:
        for url, body in [(URL, good), (DRIVE, dict(all=True, confirmation=review["confirmation"]))]:
            assert TestClient(app).post(url, json=body, headers=headers).status_code in (401, 403)
            assert rust_server.post(url, json=body, headers=headers).status_code in (401, 403)
            assert rust_server.post(url.replace("/api/", "/bridge/"), json=body, headers=headers).status_code in (404, 405)
    assert trash(owner) == mine
    assert [row["name"] for row in owner.get("/api/drive/browse?scope=trash").json()["items"]] == ["gone.txt"]


@pytest.mark.parametrize("keyed", [True, False])
def test_a_window_of_the_desktop_deletes_for_good_only_with_her_key(keyed):
    owner, user = account()
    desktop = pair(owner)
    source = upload(owner, private_owner(user), "gone.png")
    discard(owner, source)
    library = next(item["id"] for item in owner.get("/api/photos/settings").json()["libraries"] if item["personal"])
    window, _ = app_session(bearer(desktop["seat_token" if keyed else "token"]), user, desktop, app="photos")
    target = dict(library=library, all=True)
    first = window.post(DRIVE, json=target)
    assert window.get("/api/photos/collections").json()["can_empty"] is keyed
    if not keyed:
        assert first.status_code == 403 and "Schlüssel" in first.json()["detail"], first.text
        return
    assert first.status_code == 200, first.text
    # The window holds photos alone: Drive's own trash stays closed to it.
    assert window.post(DRIVE, json=dict(all=True)).status_code == 403
    result = window.post(DRIVE, json=dict(target, confirmation=first.json()["confirmation"]))
    assert result.status_code == 200, result.text
    assert owner.get("/api/files/" + source["id"]).status_code == 404


def test_the_managers_of_a_project_empty_its_drive_trash_and_nobody_else():
    owner, _ = account()
    manager, who_manages = account()
    editor, who_edits = account()
    reader, who_reads = account()
    stranger, _ = account()
    project = shared_library(owner, who_manages, role="manager")
    set_role(owner, project, who_edits, "editor")
    set_role(owner, project, who_reads, "reader")
    folder = project_folder(owner, project, "Material")
    response = owner.post("/api/files", files={"file": ("plan.txt", b"plan")}, data={"folder": folder["id"]})
    assert response.status_code == 200, response.text
    file = discard(owner, response.json())
    # The project's photo library is not Drive's to empty.
    picture = discard(owner, upload(owner, project, "picture.png"))
    # Desktops of members that were away: one had not yet moved its copy to the trash, one had. And a stranger's.
    behind = [paired(client, ["drive"])[0] for client in (editor, reader)]
    outside = paired(stranger, ["drive"])[0]
    for client in (editor, reader, stranger):
        assert client.get("/api/drive/browse?scope=trash").json()["can_empty"] is False
        for body in (dict(all=True), dict(files=[file["id"]])):
            refused = client.post(DRIVE, json=body)
            assert refused.status_code == 409 and "plan.txt" not in refused.text, (refused.status_code, refused.text)
    listing = manager.get("/api/drive/browse?scope=trash").json()
    with connection() as db:
        stored = db.execute("SELECT data_owner::text o,folder_id,trashed,current,purpose FROM files WHERE id=%s", (file["id"],)).fetchone()
    assert listing["can_empty"] is True and {row["id"]: row["can_purge"] for row in listing["items"]} == {
        file["id"]: True, picture["id"]: False}, (listing, stored, project.project_id)
    review = manager.post(DRIVE, json=dict(all=True))
    assert review.status_code == 200, review.text
    assert [(f["name"], f["project"]) for f in review.json()["files"]] == [("plan.txt", "Projekt „Photo project“")]
    # A signature seen by the manager is no use to another account.
    assert editor.post(DRIVE, json=dict(all=True, confirmation=review.json()["confirmation"])).status_code == 409
    cursors = [d.get("/bridge/drive/inventory").json()["cursor"] for d in (*behind, outside)]
    result = manager.post(DRIVE, json=dict(all=True, confirmation=review.json()["confirmation"]))
    assert result.status_code == 200, result.text
    # Every member's old position is refused; the fresh one confirms the removal. A stranger keeps his and learns
    # nothing.
    for device, cursor in zip(behind, cursors):
        assert device.get("/bridge/drive/changes", params=dict(cursor=cursor)).status_code == 409
        fresh = device.get("/bridge/drive/inventory").json()
        assert file["id"] not in [row["id"] for row in fresh["items"]]
        heard = device.post("/bridge/drive/changes", json=dict(cursor=fresh["cursor"], files=[file["id"]], folders=[]))
        assert heard.status_code == 200 and heard.json()["files"] == [file["id"]], heard.text
    assert outside.get("/bridge/drive/changes", params=dict(cursor=cursors[-1])).status_code == 200
    heard = outside.post("/bridge/drive/changes", json=dict(cursor=cursors[-1], files=[file["id"]], folders=[]))
    assert heard.json()["files"] == [], heard.text
    assert owner.get("/api/files/" + file["id"]).status_code == 404
    assert owner.get("/api/files/" + picture["id"]).status_code == 200
    with connection() as db:
        assert db.execute("SELECT (data_owner).project_id p FROM events WHERE kind='file.purged' AND payload->>'id'=%s",
                          (file["id"],)).fetchone()["p"] == project.project_id


@pytest.mark.parametrize("held", ["reading mark", "task"])
def test_a_project_something_holds_stays_behind_and_the_rest_goes(held):
    owner, user = account()
    member, who = account()
    project = shared_library(owner, who, role="editor")
    folder = project_folder(owner, project, "Material")
    response = owner.post("/api/files", files={"file": ("plan.txt", b"plan")}, data={"folder": folder["id"]})
    used = discard(owner, response.json())
    mine = discard(owner, owner.post("/api/files", files={"file": ("mine.txt", b"mine")}).json())
    with connection() as db:
        if held == "task":
            task = native_worker.running_task(user)
            db.execute("UPDATE tasks SET media_file=%s WHERE id=%s", (used["id"], task["id"]))
        else:
            db.execute("""INSERT INTO reader_marks(id,data_owner,author_id,file_id,page,quote,note)
                          VALUES(gen_random_uuid(),%s,%s,%s,1,'q','private')""", (project, who["id"], used["id"]))
    # Named entries are all or nothing.
    refused = owner.post(DRIVE, json=dict(files=[used["id"], mine["id"]]))
    assert refused.status_code == 409 and "plan.txt" in refused.text, refused.text
    review = owner.post(DRIVE, json=dict(all=True))
    assert review.status_code == 200, review.text
    assert [f["name"] for f in review.json()["files"]] == ["mine.txt"]
    line, = [s["reason"] for s in review.json()["stays"]]
    assert "Photo project" in line and "plan.txt" in line and "bleibt" in line, line
    result = owner.post(DRIVE, json=dict(all=True, confirmation=review.json()["confirmation"]))
    assert result.status_code == 200, result.text
    assert owner.get("/api/files/" + mine["id"]).status_code == 404
    # Nothing but the held project: its line is the answer.
    alone = owner.post(DRIVE, json=dict(all=True))
    assert alone.status_code == 409 and alone.json()["detail"] == line, alone.text
    with connection() as db:
        assert db.execute("SELECT 1 FROM files WHERE id=%s", (used["id"],)).fetchone()


def test_a_projects_file_loses_the_shares_other_members_gave():
    owner, _ = account()
    manager, who = account()
    _, guest = account()
    project = shared_library(owner, who, role="manager")
    folder = project_folder(owner, project, "Material")
    response = owner.post("/api/files", files={"file": ("plan.txt", b"plan")}, data={"folder": folder["id"]})
    file = response.json()
    grant(owner, file, guest)
    discard(owner, file)
    review = manager.post(DRIVE, json=dict(all=True))
    assert review.status_code == 200 and review.json()["shares"] == 1, review.text
    result = manager.post(DRIVE, json=dict(all=True, confirmation=review.json()["confirmation"]))
    assert result.status_code == 200, result.text
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM drive_shares").fetchone()["n"] == 0


def test_the_search_for_the_newest_deletion_walks_its_own_index():
    _, user = account()
    with connection() as db:
        db.execute("""INSERT INTO events(data_owner,kind,payload) SELECT ROW(%s,NULL)::lumen_data_owner,'file.updated',
                      jsonb_build_object('id',%s::text) FROM generate_series(1,50000)""", (user["id"], user["id"]))
        db.execute("ANALYZE events")
    with connection(user["id"]) as db:
        plan = "\n".join(row["QUERY PLAN"] for row in db.execute(
            """EXPLAIN SELECT max(id) FROM events WHERE kind='drive.purged'
               AND subject=ANY(ARRAY(SELECT (d).user_id::text FROM (SELECT lumen_data_destinations() AS d) o))
               AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations()))"""))
        assert db.execute("SELECT current_user u").fetchone()["u"] == "lumen_app"
    assert "events_drive_purged" in plan, plan


def test_no_tool_and_no_tool_contract_offers_permanent_deletion():
    contract = json.loads((ROOT / "server/tool_contract.json").read_text())["tools"]
    trash_tool = contract["lumen_trash"]
    assert trash_tool["inputSchema"]["properties"]["action"]["enum"] == ["trash", "restore"]
    forbidden = re.compile(r"purge|forever|permanent(ly)?[_ ]delet|empty[_ ](the[_ ])?(trash|bin)|delete[_ ]for[_ ]good", re.I)
    for name, spec in contract.items():
        schema = json.dumps({key: value for key, value in spec.items() if key == "inputSchema"})
        assert not forbidden.search(name + schema), name
    # Only the page's own routes and views reach the code that deletes; no tool module does.
    may = {"api.rs", "drive.rs", "photo_albums.rs", "drive_edit/trash.rs", "lib.rs"}
    for file in (ROOT / "rust/src").rglob("*.rs"):
        name = file.relative_to(ROOT / "rust/src").as_posix()
        if name not in may and not name.startswith("purge/"):
            # The clock finishes a mail deletion she made (`purge::mail::due`): it forgets, it deletes nothing new.
            source = file.read_text()
            # An entry that left the password catalogue takes its words out of her receipts.
            for own, call in [("service_calls.rs", "crate::purge::mail::due(db)"),
                              ("vault_catalogue.rs", "crate::purge::receipts::vault("),
                              ("news.rs", "crate::purge::receipts::things(&made)")]:
                if name == own:
                    source = source.replace(call, "", 1)
            assert not re.search(r"\bpurge::|drive_edit::trash::purge", source), name
    routes = (ROOT / "rust/src/api.rs").read_text()
    assert routes.count("crate::purge::trash") == 1 and routes.count("drive_edit::trash::purge") == 1
    assert "/bridge/trash" not in routes and "/bridge/drive/trash" not in routes
    owner, user = account()
    mine = binned(owner, "one")
    chat = native_worker.running_task(user, tools_enabled=True)
    for name, arguments in [
        ("lumen_trash", dict(action="purge", items=[dict(kind="note", id=str(uuid4()), revision=1)])),
        ("lumen_trash", dict(action="delete", items=[dict(kind="note", id=str(uuid4()), revision=1)])),
        ("lumen_bookmarks_save", dict(tiles=[dict(id=mine[0], deleted=True)])),
    ]:
        with pytest.raises(HTTPException):
            tool_dispatch.invoke(chat, name, arguments)
    assert trash(owner) == mine


BINS = dict(
    documents=("deleted=true", "deleted=false", "title='—',body=''", "body='again'"),
    inbox_calendar_events=("payload=payload||'{\"_trashed\":true}'", "payload=payload-'_trashed'",
                           "payload='{\"_trashed\":true}'", "payload=payload||'{\"title\":\"again\"}'"),
    mail_drafts=("state='declined'", "state='pending'", "recipients='[]',subject='—',body='',details='{}'", "subject='again'"),
    code_library=("archived=true", "archived=false", "title='—',description='',definition='{}'", "title='again'"),
    project_collections=("archived=true", "archived=false", "title='—',notes=''", "notes='again'"),
    project_items=("archived=true", "archived=false", "title='—',notes='',goal='',attachments='[]'", "title='again'"),
)


@pytest.mark.parametrize("table", BINS)
def test_the_database_keeps_a_purged_row_in_its_bin_and_empty(table):
    enter, leave, empty, refill = BINS[table]
    _, user = account()
    with connection() as db:
        db.autocommit = True
        assert db.execute("SELECT has_column_privilege('lumen_app',%s,'purged','UPDATE') p", (table,)).fetchone()["p"]
        # A row without what it refers to, enough for its own rules.
        db.execute("SET session_replication_role=replica")
        columns = db.execute(
            """SELECT a.attname name, format_type(a.atttypid,NULL) kind FROM pg_attribute a
               LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
               WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped AND a.attnotnull
                 AND d.oid IS NULL AND a.attgenerated=''""", (table,)).fetchall()
        values = {"uuid": "gen_random_uuid()", "text": "'x'", "integer": "1", "jsonb": "'{}'", "boolean": "false",
                  "bytea": "''", "lumen_data_owner": "ROW(gen_random_uuid(),NULL)",
                  "timestamp with time zone": "now()"}
        fixed = dict(documents=dict(kind="'note'"), inbox_calendar_events=dict(ends_at="now()+interval '1 hour'"), code_library=dict(kind="'tool'"), project_items=dict(kind="'manual'"))
        names = [c["name"] for c in columns]
        # project_items: a task has a parent.
        extra = dict(project_items=dict(parent_id="gen_random_uuid()")).get(table, {})
        row = [fixed.get(table, {}).get(c["name"], values[c["kind"]]) for c in columns]
        db.execute(f"INSERT INTO {table}({','.join([*names, *extra])}) VALUES({','.join([*row, *extra.values()])})")
        db.execute("SET session_replication_role=origin")
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(f"UPDATE {table} SET {leave}, purged=now()")
        db.execute(f"UPDATE {table} SET {enter}")
        db.execute(f"UPDATE {table} SET {empty}, purged=now()")
        for change in (leave, refill, "purged=NULL"):
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute(f"UPDATE {table} SET {change}")
        # A change of owner and a write that changes nothing stay possible.
        column = dict(code_library="owner_id", project_collections="owner_id", documents="data_owner",
                      mail_drafts="data_owner").get(table)
        db.execute(f"UPDATE {table} SET {empty}")
        if column:
            value = "ROW(%s,NULL)" if column == "data_owner" else "%s"
            db.execute(f"UPDATE {table} SET {column}={value}", (user["id"],))
        db.execute(f"DELETE FROM {table}")


def test_a_foreign_key_action_still_reaches_a_purged_row():
    owner, user = account()
    task = native_worker.running_task(user)
    with connection() as db:
        entry = db.execute("INSERT INTO code_library(id,owner_id,kind,title,definition) VALUES(gen_random_uuid(),%s,'tool','Old','{}') RETURNING id",
                           (user["id"],)).fetchone()["id"]
        db.execute("UPDATE code_library SET archived=true,purged=now(),last_task=%s WHERE id=%s", (task["id"], entry))
        db.execute("DELETE FROM tasks WHERE id=%s", (task["id"],))
        assert db.execute("SELECT last_task FROM code_library WHERE id=%s", (entry,)).fetchone()["last_task"] is None
