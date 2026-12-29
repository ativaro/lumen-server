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


def look(analysis, without=()):
    """What the photo clock asks for (`photo_producer::candidates_sql`): open analyses, or open previews."""
    producer = (SRC / "photo_producer.rs").read_text()
    query = (SRC / "access/photo_candidates.sql").read_text()
    for name in ("open", "folders", "due", "history"):
        query = query.replace("{" + name + "}", (SRC / f"access/photo_{name}.sql").read_text())
    query = query.replace("{analysis}", "$3")
    people = "ARRAY[" + ",".join(f"'{one}'" for one in without) + "]::uuid[]"
    return (query.replace("{each}", re.search(r'"\{each\}", "(\d+)"', producer)[1])
            .replace("$1", "ARRAY['image/jpeg','image/webp','video/mp4']").replace("$2", people).replace("$3", str(analysis)))


@pytest.mark.parametrize("analysis", [False, True])
def test_photo_clock_walks_each_library_in_the_order_of_its_index(analysis):
    """Never sorts a whole import to name its first photos; work that exists is found by photo and by import."""
    with connection() as db:
        text = plan(db, look(analysis))
    walks = [part for part in text.split("Limit") if "files_space_feed" in part]
    assert len(walks) == 2 and all("Scan Backward using files_space_feed" in part for part in walks), text
    assert not any("Sort" in part.split("files_space_feed")[0] for part in walks), text
    assert "tasks_media_file" in text and (analysis or "tasks_photo_import" in text), text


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
