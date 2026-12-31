"""Row security on events: which foreign file and folder events a Drive recipient reads, and that finding
this out never walks the files, or the shared set, once per event."""
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from accounts import create_user
from database import DataOwner, connection

PAGE = "SELECT to_jsonb(e)-'subject'-'family' FROM events e WHERE id>0 ORDER BY id LIMIT 200"


def person(db):
    return create_user(uuid4().hex + "@test.invalid", "Test", "a sufficiently long test phrase", db=db)["id"]


def folder(db, owner, parent=None, trashed=False):
    identity = uuid4()
    db.execute(
        "INSERT INTO file_folders(id,name,parent_id,data_owner,trashed) VALUES (%s,%s,%s,%s,%s)",
        (identity, identity.hex, parent, owner, trashed),
    )
    return identity


def file(db, owner, folder_id=None, *, family=None, version=1, current=True, trashed=False):
    identity = uuid4()
    db.execute(
        "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version,current,folder_id,trashed)"
        " VALUES (%s,%s,%s,%s,'text/plain',1,'0',%s,%s,%s,%s,%s)",
        (identity, owner, owner.user_id, identity.hex, family or identity, version, current, folder_id, trashed),
    )
    return identity


def share(db, kind, resource, owner, recipient, role="reader"):
    identity = uuid4()
    db.execute(
        "INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role)"
        " VALUES (%s,%s,%s,%s,%s,%s)",
        (identity, kind, resource, owner.user_id, recipient, role),
    )
    return identity


def emit(db, owner, kind, payload):
    return db.execute(
        "INSERT INTO events(data_owner,kind,payload) VALUES (%s,%s,%s) RETURNING id", (owner, kind, Jsonb(payload))
    ).fetchone()["id"]


def test_foreign_personal_events_do_not_cost_a_role_lookup_each(isolated_database):
    with connection() as db:
        owner, reader = person(db), person(db)
        for _ in range(70):
            emit(db, DataOwner(owner), "chat.changed", {})
        mine = emit(db, DataOwner(reader), "chat.changed", {})

    # Count work in this transaction, independent of server load or other readers.
    with connection() as db:
        db.execute("SET LOCAL track_functions = 'all'")
        db.execute("SET LOCAL ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id', %s, true)", (str(reader),))
        assert [row["id"] for row in db.execute("SELECT id FROM events ORDER BY id LIMIT 200")] == [mine]
        db.execute("RESET ROLE")
        calls = {row["funcname"]: row["calls"] for row in db.execute(
            "SELECT funcname,calls FROM pg_stat_xact_user_functions "
            "WHERE funcname IN ('lumen_data_role','lumen_collection_role')"
        )}
        assert sum(calls.values()) <= 2, calls


def test_both_project_destinations_follow_current_membership_and_account_state(isolated_database):
    with connection() as db:
        owner, reader = person(db), person(db)
        project = uuid4()
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES (%s,%s,'Shared')", (project, owner))
        db.execute("INSERT INTO project_collection_members VALUES (%s,%s,'reader')", (project, reader))
        mine = emit(db, DataOwner(reader), "notification.changed", {})
        emit(db, DataOwner(owner), "notification.changed", {})
        material = emit(db, DataOwner(owner, project), "document.changed", {})
        direct = db.execute(
            "INSERT INTO events(project_id,kind,payload) VALUES (%s,'project.changed','{}') RETURNING id", (project,)
        ).fetchone()["id"]

    def visible():
        with connection(reader) as db:
            return {row["id"] for row in db.execute("SELECT id FROM events")}

    assert visible() == {mine, material, direct}
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (project, reader))
    assert visible() == {mine}
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (reader,))
    assert visible() == set()


def test_shared_file_and_folder_events_are_read_by_exactly_the_recipient(isolated_database):
    with connection() as db:
        o, r, s, x = (person(db) for _ in range(4))
        owner, other, reader = DataOwner(o), DataOwner(x), DataOwner(r)
        project = uuid4()
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES (%s,%s,'Materials')", (project, o))
        in_project = DataOwner(o, project)

        shared = file(db, owner)
        share(db, "file", shared, owner, r)
        old = file(db, owner, current=False)
        file(db, owner, family=old, version=2)
        share(db, "file", old, owner, r)
        old_version = uuid4()
        db.execute(
            "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version,current)"
            " VALUES (%s,%s,%s,'older','text/plain',1,'0',%s,3,false)",
            (old_version, owner, o, old),
        )
        edited = file(db, owner)
        share(db, "file", edited, owner, r, "editor")
        project_file = file(db, in_project)
        share(db, "file", project_file, in_project, r)
        revoked = file(db, owner)
        db.execute("DELETE FROM drive_shares WHERE id=%s", (share(db, "file", revoked, owner, r),))
        trashed = file(db, owner, trashed=True)
        share(db, "file", trashed, owner, r)
        private = file(db, owner)

        top = folder(db, owner)
        share(db, "folder", top, owner, r)
        sub = folder(db, owner, top)
        inside = file(db, owner, sub)
        binned = folder(db, owner, top, trashed=True)
        hidden = file(db, owner, binned)
        withdrawn = folder(db, owner)
        withdrawn_file = file(db, owner, withdrawn)
        db.execute("DELETE FROM drive_shares WHERE id=%s", (share(db, "folder", withdrawn, owner, r),))
        closed = folder(db, owner)

        def named(identity=None, family=None):
            return {k: str(v) for k, v in (("id", identity), ("family", family)) if v is not None}

        # name: (event owner, kind, payload, whether the recipient reads it through a share)
        cases = {
            "shared file by id": (owner, "file.updated", named(shared), True),
            "shared file by family": (owner, "file.trashed", named(family=shared), True),
            "both keys": (owner, "file.created", named(shared, shared), True),
            "earlier version by id": (owner, "file.created", named(old_version), True),
            "only the family is shared": (owner, "file.created", named(private, shared), True),
            "only the id is shared": (owner, "file.created", named(shared, private), True),
            "garbled id, shared family": (owner, "file.updated", {"id": "x", "family": str(shared)}, True),
            "garbled family, shared id": (owner, "file.updated", {"id": str(shared), "family": "x"}, True),
            "editor share": (owner, "file.updated", named(edited), True),
            "project file": (in_project, "file.updated", named(project_file), True),
            "file below a shared folder": (owner, "file.created", named(inside), True),
            "shared folder": (owner, "folder.changed", named(top), True),
            "subfolder": (owner, "folder.created", named(sub), True),
            "revoked file by id": (owner, "file.updated", named(revoked), False),
            "revoked file by family": (owner, "file.updated", named(family=revoked), False),
            "trashed shared file": (owner, "file.trashed", named(trashed, trashed), False),
            "unshared file": (owner, "file.updated", named(private, private), False),
            "file in a trashed subfolder": (owner, "file.updated", named(hidden, hidden), False),
            "trashed subfolder": (owner, "folder.changed", named(binned), False),
            "file in a withdrawn folder": (owner, "file.updated", named(withdrawn_file), False),
            "withdrawn folder": (owner, "folder.changed", named(withdrawn), False),
            "unshared folder": (owner, "folder.changed", named(closed), False),
            "other owner names the shared id": (other, "file.updated", named(shared), False),
            "other owner names the shared family": (other, "file.updated", named(family=shared), False),
            "other owner names the shared folder": (other, "folder.changed", named(top), False),
            "personal event names the project file": (owner, "file.updated", named(project_file, project_file), False),
            "project event names the personal file": (in_project, "file.updated", named(shared, shared), False),
            "no keys": (owner, "file.updated", {}, False),
            "null keys": (owner, "file.updated", {"id": None, "family": None}, False),
            "numbers as keys": (owner, "file.updated", {"id": 7, "family": 7}, False),
            "no uuid": (owner, "file.updated", {"id": "x", "family": ""}, False),
            "upper case spelling": (owner, "file.updated", {"id": str(shared).upper(), "family": str(shared).upper()}, False),
            "braced spelling": (owner, "file.updated", {"id": "{%s}" % shared, "family": shared.hex}, False),
            "another kind names the file": (owner, "document.changed", named(shared, shared), False),
            "folder kind names the file": (owner, "folder.changed", named(shared), False),
            "file kind names the folder": (owner, "file.updated", named(top), False),
            "folder without id": (owner, "folder.changed", {}, False),
        }
        events = {name: emit(db, case[0], case[1], case[2]) for name, case in cases.items()}
        mine = emit(db, reader, "file.updated", named(private))

    def read(user):
        with connection(user) as db:
            seen = {row["id"] for row in db.execute("SELECT id FROM events")}
        return {name for name, identity in events.items() if identity in seen}, mine in seen

    assert read(r) == ({name for name, case in cases.items() if case[3]}, True)
    assert read(o) == ({name for name, case in cases.items() if case[0] != other}, False)
    assert read(x) == ({name for name, case in cases.items() if case[0] == other}, False)
    assert read(s) == (set(), False)


def nodes(plan):
    yield plan
    for child in plan.get("Plans", ()):
        yield from nodes(child)


@pytest.mark.parametrize("analyzed", [False, True], ids=["without statistics", "analyzed"])
def test_foreign_file_events_never_walk_the_files_or_the_shared_set_per_event(isolated_database, analyzed):
    with connection() as db:
        o, r, s, x = (person(db) for _ in range(4))
        owner, other = DataOwner(o), DataOwner(x)
        top = folder(db, owner)
        share(db, "folder", top, owner, r)
        for _ in range(200):
            file(db, owner, top)
            file(db, other)
        # Two files with many versions and one upload event each, as the upload writer records them.
        for versioned, place in ((owner, top), (other, None)):
            family = None
            for version in range(1, 41):
                identity = file(db, versioned, place, family=family, version=version, current=version == 40)
                family = family or identity
                emit(db, versioned, "file.created", {"id": str(identity), "family": str(family)})
        for _ in range(20):
            emit(db, owner, "folder.changed", {"id": str(top)})
            emit(db, other, "folder.changed", {"id": str(folder(db, other))})
            emit(db, other, "file.updated", {})
        if analyzed:
            db.execute("ANALYZE files, file_folders, events, drive_shares")

    # 61: the share itself tells the recipient's Photos once (migration 560).
    for user, expected in ((r, 61), (s, 0)):
        with connection(user) as db:
            assert len(db.execute(PAGE).fetchall()) == expected
            plan = db.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + PAGE).fetchone()["QUERY PLAN"][0]["Plan"]
        for node in nodes(plan):
            if node.get("Function Name", "").startswith("lumen_drive_shared_"):
                assert node["Actual Loops"] <= 1, node
            # What runs once per event touches a row or two. An index may hand over all versions of a shared
            # file; the heap scan above it stops at the first.
            if node["Actual Loops"] > 1 and node["Node Type"] != "Bitmap Index Scan":
                touched = node["Actual Rows"] + sum(
                    node.get("Rows Removed by " + what, 0) for what in ("Filter", "Join Filter", "Index Recheck")
                )
                assert touched <= 3, node
