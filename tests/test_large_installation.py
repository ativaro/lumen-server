"""Work per page or clock tick, independent of the speed of the host."""
import re
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg import sql

from database import DataOwner, connection
from native_worker import step
from test_event_read_rule import file, folder, person

pytestmark = pytest.mark.usefixtures("isolated_database")
SRC = Path(__file__).resolve().parents[1] / "rust/src"


def test_idle_clock_does_not_walk_the_ancestors_of_every_file():
    with connection() as db:
        db.execute(sql.SQL("ALTER DATABASE {} SET track_functions='all'").format(sql.Identifier(db.info.dbname)))
        owner = DataOwner(person(db))
        root = folder(db, owner)
        db.execute("INSERT INTO photo_libraries(data_owner,folder_id,enabled) VALUES(%s,%s,true)", (owner, root))
        for _ in range(5):
            image = file(db, owner, folder(db, owner, root))
            db.execute("UPDATE files SET mime='image/jpeg' WHERE id=%s", (image,))
            db.execute("INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,processor_version)"
                       " VALUES(%s,%s,%s,%s,1,1,1)", (image, owner, image, image))
            file(db, owner, folder(db, owner))
    step("documents")
    with connection() as db:
        db.execute("UPDATE document_preparations SET state='complete'")
        before = db.execute("SELECT coalesce(sum(calls),0) n FROM pg_stat_user_functions "
                            "WHERE funcname='lumen_photo_contains'").fetchone()["n"]
    assert not step("photos", {"LUMEN_PHOTO_AI_BIN": "/nonexistent"})["created"]
    assert not step("documents")["enqueued"]
    with connection() as db:
        assert db.execute("SELECT coalesce(sum(calls),0) n FROM pg_stat_user_functions "
                          "WHERE funcname='lumen_photo_contains'").fetchone()["n"] == before


def test_clock_folders_agree_with_ancestor_walk_for_every_owner_and_without_folder():
    with connection() as db:
        user, other, project = person(db), person(db), uuid4()
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES (%s,%s,'Library')", (project, user))
        own, shared, off = DataOwner(user), DataOwner(user, project), DataOwner(other)
        root = folder(db, own)
        child = folder(db, own, root)
        gone = folder(db, own, root, trashed=True)
        folder(db, own, gone)
        folder(db, own)
        deep = folder(db, shared)
        disabled = folder(db, off)
        for owner, start, enabled in [(own, root, True), (shared, deep, True), (off, disabled, False)]:
            db.execute("INSERT INTO photo_libraries(data_owner,folder_id,enabled) VALUES(%s,%s,%s)",
                       (owner, start, enabled))
        for _ in range(33):
            deep = folder(db, shared, deep)
        file(db, own, None)
        db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,folder_id)"
                   " SELECT gen_random_uuid(),data_owner,owner_user_id,id::text,'text/plain',1,'0',gen_random_uuid(),id"
                   " FROM file_folders")
        # One library per owner in storage. Exercise overlapping roots separately, only in this transaction.
        def compare():
            folders = (SRC / "access/photo_folders.sql").read_text()
            assert not db.execute(f"SELECT id FROM files f WHERE (NOT lumen_photo_contains(data_owner,folder_id))"
                                  f" IS DISTINCT FROM ((folder_id IN ({folders})) IS NOT TRUE)").fetchall()
        compare()
        db.execute("CREATE TEMP TABLE photo_libraries AS SELECT * FROM public.photo_libraries")
        db.execute("INSERT INTO photo_libraries(data_owner,folder_id,enabled) VALUES(%s,%s,true)", (own, child))
        compare()


def plan(db, statement):
    db.execute("SET LOCAL enable_seqscan=off")
    return "\n".join(row["QUERY PLAN"] for row in db.execute("EXPLAIN " + statement))


def test_preview_submission_rechecks_existing_work_by_file_and_import_under_rls():
    with connection() as db:
        user = person(db)
        image = file(db, DataOwner(user))
    with connection(user) as db:
        query = (SRC / "photo_latest_preview.sql").read_text().replace("$1", f"'{image}'::uuid")
        for active in ("true", "false"):
            text = plan(db, query.replace("$2", active))
            assert "tasks_media_file" in text and "tasks_photo_import" in text, text


def test_the_last_run_of_each_routine_is_read_from_its_index():
    """The page of the routines asks for one run of each, however many have run before."""
    last = "FROM tasks t WHERE t.routine_id=r.id ORDER BY t.created DESC,t.id DESC LIMIT 1"
    assert last in (SRC / "routines.rs").read_text()
    with connection() as db:
        user = person(db)
    with connection(user) as db:
        text = plan(db, f"SELECT (SELECT t.state {last}) FROM routines r")
    assert "tasks_routine_recent" in text and "Sort" not in text, text


def look(analysis, without=()):
    """What the photo clock asks for (`photo_producer::candidates_sql`): open analyses, or open previews."""
    producer = (SRC / "photo_producer.rs").read_text()
    query = (SRC / "access/photo_candidates.sql").read_text()
    for name in ("libraries", "open", "folders", "due", "history"):
        query = query.replace("{" + name + "}", (SRC / f"access/photo_{name}.sql").read_text())
    query = query.replace("{part}", "$3")
    people = "ARRAY[" + ",".join(f"'{one}'" for one in without) + "]::uuid[]"
    return (query.replace("{each}", re.search(r'"\{each\}", "(\d+)"', producer)[1])
            .replace("$1", "ARRAY['image/jpeg','image/webp','video/mp4']").replace("$2", people).replace("$3", "'analysis'" if analysis else "'preview'"))


@pytest.mark.parametrize("analysis", [False, True])
def test_photo_clock_walks_each_library_in_the_order_of_its_index(analysis):
    """Never sorts a whole import to name its first photos; work that exists is found by photo and by import."""
    with connection() as db:
        text = plan(db, look(analysis))
    walks = [part for part in text.split("Limit") if "files_space_feed" in part]
    assert len(walks) == 2 and all("Scan Backward using files_space_feed" in part for part in walks), text
    assert not any("Sort" in part.split("files_space_feed")[0] for part in walks), text
    assert "tasks_media_file" in text and (analysis or "tasks_photo_import" in text), text


@pytest.mark.parametrize("condition", [
    "state='running' AND lease_until<now()",
    "state IN ('running','device_running','pause_requested') AND lease_until<now()",
    "state='queued' AND target='server'",
    "state='waiting_device' AND expires<now()",
    "state='waiting_approval'",
    "kind IN ('photo_process','photo_analyze','photo_import','photo_edit','photo_ocr')"
    " AND state IN ('completed','cancelled','failed','interrupted') AND lease_until<now()",
])
def test_clock_looks_only_at_outstanding_tasks(condition):
    with connection() as db:
        text = plan(db, "SELECT id FROM tasks WHERE " + condition + " FOR UPDATE")
        assert "tasks_clock" in text, text


@pytest.mark.parametrize("table", ["tasks", "files", "file_folders", "documents", "assistant_tool_calls"])
def test_reading_many_rows_checks_neither_each_row_nor_the_projects_of_others(table):
    with connection() as db:
        user, other = person(db), person(db)
        owner = DataOwner(user)
        for _ in range(12):
            identity = uuid4()
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES (%s,%s,'Other')", (identity, other))
            db.execute("INSERT INTO tasks(id,actor_id,data_owner,title,prompt,idempotency_key,request_hash,conversation_id)"
                       " VALUES(%s,%s,%s,'Test','Test',%s,'test',%s)", (identity, user, owner, str(identity), identity))
            db.execute("INSERT INTO documents(id,author_id,data_owner,kind,title) VALUES(%s,%s,%s,'note','Test')",
                       (identity, user, owner))
            file(db, owner)
            folder(db, owner)
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,actor_id,data_owner,name,arguments)"
                       " VALUES(%s,%s,%s,%s,'test','{}')", (identity, identity, user, owner))
    with connection() as db:
        db.execute("SET LOCAL track_functions='all'")
        db.execute("SET LOCAL ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id', %s, true)", (str(user),))
        assert len(db.execute(sql.SQL("SELECT id FROM {}").format(sql.Identifier(table))).fetchall()) == 12
        db.execute("RESET ROLE")
        calls = db.execute("SELECT calls FROM pg_stat_xact_user_functions WHERE funcname='lumen_data_role'").fetchone()
        assert not calls or calls["calls"] < 12, calls


def test_owner_sets_match_roles_including_inactive_and_project_access():
    with connection() as db:
        manager, reader, editor, stranger, project = *(person(db) for _ in range(4)), uuid4()
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES (%s,%s,'Shared')", (project, manager))
        for member, role in [(reader, "reader"), (editor, "editor")]:
            db.execute("INSERT INTO project_collection_members VALUES (%s,%s,%s)", (project, member, role))
        rows = {}
        for owner in [DataOwner(manager), DataOwner(editor), DataOwner(manager, project)]:
            key = file(db, owner)
            rows[key] = owner
            db.execute("INSERT INTO file_folders(id,name,data_owner) VALUES(%s,%s,%s)", (key, key.hex, owner))
            db.execute("INSERT INTO tasks(id,actor_id,data_owner,title,prompt,idempotency_key,request_hash,conversation_id)"
                       " VALUES(%s,%s,%s,'Test','Test',%s,'test',%s)", (key, manager, owner, str(key), key))
            db.execute("INSERT INTO documents(id,author_id,data_owner,kind,title) VALUES(%s,%s,%s,'note','Test')",
                       (key, manager, owner))
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,actor_id,data_owner,name,arguments)"
                       " VALUES(%s,%s,%s,%s,'test','{}')", (key, key, manager, owner))

    def compare(user):
        with connection(user) as db:
            roles = {key: db.execute("SELECT lumen_data_role(%s) AS role", (owner,)).fetchone()["role"]
                     for key, owner in rows.items()}
            for table in ["tasks", "files", "file_folders", "documents", "assistant_tool_calls"]:
                query = sql.SQL("SELECT id FROM {}").format(sql.Identifier(table))
                assert {r["id"] for r in db.execute(query)} == {k for k, v in roles.items() if v}
                if table != "documents":  # Only its read policy changed.
                    expected = {k for k, v in roles.items() if v in ("manager", "editor")
                                and (table != "assistant_tool_calls" or user == manager)}
                    assert {r["id"] for r in db.execute(query + sql.SQL(" FOR UPDATE"))} == expected
            if user == editor:
                for table, index in [("tasks", "tasks_owner"), ("files", "files_owner_purpose")]:
                    text = plan(db, "SELECT id FROM " + table)
                    assert index in text and "Index Cond: (data_owner" in text, text
                # Each arm of the Drive merge reads a single owner in page order.
                recent = plan(db, "SELECT id FROM files WHERE (data_owner).user_id=lumen_uid()"
                                  " AND current AND purpose='user' ORDER BY updated DESC,id LIMIT 101")
                assert "files_drive_recent" in recent and "Index Cond: ((data_owner).user_id" in recent, recent

    for user in (manager, reader, editor, stranger):
        compare(user)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (editor,))
    compare(editor)


def test_calendar_events_use_the_visible_calendar_keys():
    with connection() as db:
        owner, reader, editor, invited, stranger = (person(db) for _ in range(5))
        active, archived = uuid4(), uuid4()
        for calendar in (active, archived):
            db.execute("INSERT INTO inbox_calendars(id,owner_id,title,archived) VALUES(%s,%s,'Calendar',%s)",
                       (calendar, owner, calendar == archived))
            for user, role, state in [(reader, "reader", "accepted"), (editor, "editor", "accepted"),
                                      (invited, "reader", "pending")]:
                db.execute("INSERT INTO inbox_calendar_members(id,calendar_id,recipient_id,role,state)"
                           " VALUES(%s,%s,%s,%s,%s)", (uuid4(), calendar, user, role, state))
            db.execute("INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)"
                       " VALUES(%s,%s,%s,'{}',now(),now()+interval '1 hour')", (uuid4(), calendar, owner))

    def compare(user):
        with connection(user) as db:
            roles = {key: db.execute("SELECT lumen_calendar_role(%s) AS role", (key,)).fetchone()["role"]
                     for key in (active, archived)}
            assert {r["calendar_id"] for r in db.execute("SELECT calendar_id FROM inbox_calendar_events")} == {
                k for k, v in roles.items() if v in ("owner", "editor", "reader")
            }

    for user in (owner, reader, editor, invited, stranger):
        compare(user)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (reader,))
    compare(reader)
    with connection(editor) as db:
        text = plan(db, "SELECT id FROM inbox_calendar_events")
        assert "inbox_calendar_event_range" in text and "Index Cond: (calendar_id" in text, text


def test_fifty_failed_previews_let_the_next_photo_through_while_they_wait():
    with connection() as db:
        owner = DataOwner(person(db))
        root = folder(db, owner)
        db.execute("INSERT INTO photo_libraries(data_owner,folder_id,enabled) VALUES(%s,%s,true)", (owner, root))
        images = sorted(file(db, owner, root) for _ in range(51))
        db.execute("UPDATE files SET mime='image/jpeg' WHERE data_owner=%s", (owner,))
        db.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,media_file,
                                       idempotency_key,request_hash,conversation_id,photo_background)
                      SELECT id,data_owner,owner_user_id,'Preview','Preview','photo_process','failed',
                             id,id::text,repeat('a',64),id,true
                      FROM files WHERE id=ANY(%s)""", (images[:50],))
        assert [row["id"] for row in db.execute(look(False))] == images[50:]
        db.execute("UPDATE tasks SET updated=now()-interval '61 seconds' WHERE media_file=ANY(%s)", (images[:50],))
        assert [row["id"] for row in db.execute(look(False))] == images[:50]


def test_idle_clock_checks_only_the_newest_current_file():
    """A generic plan for a variable time window must not walk the whole table when nothing arrived."""
    code = (SRC / "access/photo_producer.rs").read_text().split("async fn file_added(")[1]
    query = re.search(r'query_scalar\(\s*"([^"]+)"', code)[1]
    with connection() as db:
        owner = DataOwner(person(db))
        old = file(db, owner)
        db.execute("UPDATE files SET created=now()-interval '1 day' WHERE id=%s", (old,))
        db.execute("SET LOCAL plan_cache_mode=force_generic_plan")
        db.execute("PREPARE arrived(double precision) AS " + query)
        assert not next(iter(db.execute("EXECUTE arrived(60)").fetchone().values()))
        file(db, owner)
        assert next(iter(db.execute("EXECUTE arrived(60)").fetchone().values()))
        text = plan(db, "EXECUTE arrived(60)")
        assert "Limit" in text and "files_user_feed" in text and "Sort" not in text, text


def test_publication_totals_personal_and_project_files_from_the_owner_index():
    code = (SRC / "access/document_index.rs").read_text().split("let used:")[1]
    query = re.search(r'query_scalar\(\s*"([^"]+)"', code)[1]
    with connection() as db:
        owner, stranger, project = person(db), person(db), uuid4()
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Archive')", (project, owner))
        for who, size in [(DataOwner(owner), 11), (DataOwner(owner, project), 23), (DataOwner(stranger), 99)]:
            item = file(db, who, current=size != 23)
            db.execute("INSERT INTO document_preparations(file_id,version,reader,state,bytes)"
                       " VALUES(%s,1,3,'complete',%s)", (item, size))
        statement = query.replace("$1", f"'{owner}'")
        assert db.execute(statement).fetchone()["coalesce"] == 34
        text = plan(db, statement)
        assert "files_owner_purpose" in text and "Index Cond: (data_owner = ANY" in text, text


def test_document_clock_finds_changes_before_sorting_the_oldest_twenty():
    code = (SRC / "access/document_index.rs").read_text().split("let fresh:")[1]
    query = re.search(r'format!\(\s*"([^"]+)"', code)[1].replace("$1", "3")
    query = query.replace("{IN_LIBRARY}", "f.folder_id IN (" + (SRC / "access/photo_folders.sql").read_text() + ")")
    with connection() as db:
        user = DataOwner(person(db))
        old = file(db, user)
        new = file(db, user)
        db.execute("INSERT INTO document_preparations(file_id,version,reader,state,resume)"
                   " SELECT id,version,3,'complete',jsonb_build_object('revision',revision) FROM files WHERE id=%s", (old,))
        assert [next(iter(row.values()))["id"] for row in db.execute(query)] == [str(new)]
        text = plan(db, query)
        assert "files_user_feed" not in text and "CTE Scan on fresh" in text, text
