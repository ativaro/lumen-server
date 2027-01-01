"""Exercise the real ownership helpers on a fresh, disposable product schema."""
import os
from uuid import uuid4

import psycopg
from psycopg.errors import InsufficientPrivilege
import pytest
from database import DataOwner, register_owner


def test_direct_helpers_keep_roles_revoke_and_private_destinations(isolated_database):
    owner, editor, reader, stranger, project, other = (uuid4() for _ in range(6))
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True) as admin:
        register_owner(admin)
        for identity in (owner,editor,reader,stranger):
            admin.execute("INSERT INTO users(id,email,name,password_hash) VALUES(%s,%s,'Synthetic','unused')",
                          (identity,str(identity)+'@example.invalid'))
        for identity in (project,other):
            admin.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Existing project')", (identity,owner))
        admin.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s),(%s,%s,%s)',
                      (project,editor,'editor',project,reader,'reader'))
        for actor, expected in ((owner,'manager'),(editor,'editor'),(reader,'reader'),(stranger,None)):
            with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
                register_owner(db)
                db.execute('SET LOCAL ROLE lumen_app')
                db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(actor),))
                role = lambda value: db.execute('SELECT lumen_data_role(%s)', (value,)).fetchone()[0]
                with pytest.raises(InsufficientPrivilege):
                    with db.transaction():
                        db.execute('SELECT lumen_data_actor_role(%s,%s)', (DataOwner(owner,project),owner))
                assert role(DataOwner(owner,project)) == expected
                assert role(DataOwner(owner)) == ('manager' if actor == owner else None)
                assert role(DataOwner(editor,project)) is None  # Real project, forged owner.
                assert role(DataOwner(None,project)) is None
                assert role(DataOwner(None)) is None
                for value in (DataOwner(owner),DataOwner(owner,project)):
                    assert db.execute('SELECT lumen_data_key(%s)', (value,)).fetchone()[0] == str(value)
                visible_sources = db.execute('''SELECT source::lumen_data_owner FROM unnest(%s::lumen_data_owner[]) source
                    WHERE lumen_data_role(source::lumen_data_owner) IS NOT NULL''',
                    ([DataOwner(owner),DataOwner(owner,project)],)).fetchall()
                assert {row[0] for row in visible_sources} == (
                    ({DataOwner(owner)} if actor == owner else set()) |
                    ({DataOwner(owner,project)} if expected else set()))
                members = db.execute('SELECT * FROM lumen_data_members(%s)', (DataOwner(owner,project),)).fetchall()
                assert set(members) == ({(owner,'manager'),(editor,'editor'),(reader,'reader')} if expected else set())
                visible = {row[0] for row in db.execute('SELECT lumen_data_destinations()').fetchall()}
                assert visible == ({DataOwner(actor)} |
                                   ({DataOwner(owner,project)} if expected else set()) |
                                   ({DataOwner(owner,other)} if actor == owner else set()))
        with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
            register_owner(db)
            db.execute('SET LOCAL ROLE lumen_app')
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(editor),))
            assert db.execute('SELECT lumen_data_role(%s)', (DataOwner(owner,project),)).fetchone()[0] == 'editor'
            admin.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project,editor))
            assert db.execute('SELECT lumen_data_role(%s)', (DataOwner(owner,project),)).fetchone()[0] is None
            assert db.execute('SELECT * FROM lumen_data_members(%s)', (DataOwner(owner,project),)).fetchall() == []
            assert {row[0] for row in db.execute('SELECT lumen_data_destinations()').fetchall()} == {DataOwner(editor)}
        admin.execute('UPDATE users SET active=false WHERE id=%s', (reader,))
        with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
            register_owner(db)
            db.execute('SET LOCAL ROLE lumen_app')
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(reader),))
            assert db.execute('SELECT lumen_data_role(%s)', (DataOwner(owner,project),)).fetchone()[0] is None
            assert db.execute('SELECT lumen_data_destinations()').fetchall() == []
        with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
            register_owner(db)
            db.execute('SET LOCAL ROLE lumen_app')
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(owner),))
            assert set(db.execute('SELECT * FROM lumen_data_members(%s)', (DataOwner(owner,project),)).fetchall()) == {(owner,'manager'),(reader,'reader')}


@pytest.fixture
def legacy_database(monkeypatch, request):
    """Reuse the disposable DB fixture, stopping only its initial schema at 157."""
    from pathlib import Path
    import database
    migration_dir = Path(__file__).parents[1] / 'server' / 'migrations'

    def legacy_schema():
        with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
            db.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY)')
            for path in sorted(migration_dir.glob('*.sql')):
                if path.name >= '158':
                    break
                db.execute(path.read_text())
                db.execute('INSERT INTO schema_migrations VALUES(%s)', (path.name,))

    monkeypatch.setattr(database, 'migrate', legacy_schema)
    request.getfixturevalue('isolated_database')
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True) as db:
        register_owner(db)
        yield db


def seed_legacy(db):
    from types import SimpleNamespace
    c = SimpleNamespace(owner=uuid4(),editor=uuid4(),reader=uuid4(),stranger=uuid4(),
                        scopes=[uuid4() for _ in range(3)],projects=[uuid4(),uuid4()],
                        folders=[uuid4() for _ in range(3)],files=[uuid4() for _ in range(3)],
                        notes=[uuid4() for _ in range(3)])
    for identity in (c.owner,c.editor,c.reader,c.stranger):
        db.execute("INSERT INTO users(id,email,name,password_hash) VALUES(%s,%s,'Synthetic','unused')",
                   (identity,str(identity)+'@example.invalid'))
    for index,scope in enumerate(c.scopes):
        db.execute("INSERT INTO workspaces VALUES(%s,'Old title',%s,%s,now())", (scope,index==0,c.owner))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')", (scope,c.owner))
        if index:
            project=c.projects[index-1]
            db.execute("INSERT INTO project_collections(id,owner_id,title,legacy_scope) VALUES(%s,%s,'Real project',%s)",
                       (project,c.owner,scope))
            for actor,role in ((c.owner,'manager'),(c.editor,'editor'),(c.reader,'reader')):
                db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)', (project,actor,role))
                if actor!=c.owner:
                    db.execute('INSERT INTO memberships VALUES(%s,%s,%s)', (scope,actor,role))
        db.execute("INSERT INTO file_folders(id,workspace_id,name) VALUES(%s,%s,'Same root')", (c.folders[index],scope))
        db.execute("""INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,storage_key)
                   VALUES(%s,%s,%s,'Same file','text/plain',3,%s,%s,%s)""",
                   (c.files[index],scope,c.owner,'a'*64,c.files[index],str(c.files[index])))
        db.execute("""INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path,ai_override)
                   VALUES(%s,%s,%s,'note','Same note','Keep text','Same path.md',true)""", (c.notes[index],scope,c.owner))
        db.execute("INSERT INTO note_collections VALUES(%s,'Same collection')", (scope,))
        db.execute("INSERT INTO knowledge_permissions(workspace_id,collection,allowed,updated_by) VALUES(%s,'Same collection',true,%s)", (scope,c.owner))
        db.execute('INSERT INTO photo_libraries(workspace_id,folder_id,enabled) VALUES(%s,%s,true)', (scope,c.folders[index]))
    db.execute("""INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role)
               VALUES(%s,'file',%s,%s,%s,'editor')""", (uuid4(),c.files[0],c.owner,c.stranger))
    db.execute("INSERT INTO project_collection_links VALUES(%s,'note',%s,now())", (c.projects[0],c.notes[0]))
    db.execute("INSERT INTO events(workspace_id,kind,payload) VALUES(%s,'note.changed','{}')",(c.scopes[0],))
    db.execute("INSERT INTO events(project_id,kind,payload) VALUES(%s,'project.changed','{}')",(c.projects[0],))
    return c


def cutover(db):
    from pathlib import Path
    migration_dir=Path(__file__).parents[1]/'server'/'migrations'
    db.execute((migration_dir/'158_ownership_cutover.sql').read_text())
    db.execute((migration_dir/'159_remove_workspace_entities.sql').read_text())


def upgrade(db):
    """The historical cut-over as its SQL, then the native run for every later migration."""
    import subprocess
    from database import database_url
    from native_worker import binary

    with db.transaction():  # The two historical files share their temporary cut-over tables.
        cutover(db)
        for name in ('158_ownership_cutover.sql', '159_remove_workspace_entities.sql'):
            db.execute('INSERT INTO schema_migrations VALUES(%s)', (name,))
    subprocess.run([str(binary()), 'migrate'], check=True, stdout=subprocess.DEVNULL, timeout=600,
                   env={**os.environ, 'LUMEN_DATABASE_URL': database_url(os.environ['LUMEN_DATABASE_URL'])})


def visible_ids(actor, table):
    from psycopg import sql
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
        register_owner(db)
        db.execute('SET LOCAL ROLE lumen_app')
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(actor),))
        return {row[0] for row in db.execute(sql.SQL('SELECT id FROM {}').format(sql.Identifier(table))).fetchall()}


def test_real_cutover_preserves_resources_roles_shares_and_project_names(legacy_database):
    from psycopg import sql
    from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation
    db=legacy_database
    c=seed_legacy(db)
    actors=(c.owner,c.editor,c.reader,c.stranger)
    before={(actor,table):visible_ids(actor,table) for actor in actors for table in ('documents','files','file_folders')}
    original={table:db.execute(sql.SQL("SELECT to_jsonb(t)-'workspace_id' FROM {} t ORDER BY id").format(sql.Identifier(table))).fetchall()
              for table in ('documents','files','file_folders','photo_libraries')}
    with db.transaction():
        cutover(db)
    for table,expected in original.items():
        assert db.execute(sql.SQL("SELECT to_jsonb(t)-'data_owner'-'owner_user_id'-'owner_project_id' FROM {} t ORDER BY id").format(sql.Identifier(table))).fetchall()==expected
    assert {(actor,table):visible_ids(actor,table) for actor in actors for table in ('documents','files','file_folders')}==before
    assert db.execute('SELECT count(*) FROM note_collections').fetchone()[0]==3
    assert db.execute('SELECT count(*) FROM knowledge_permissions').fetchone()[0]==3
    assert db.execute('SELECT resource_id FROM project_collection_links').fetchone()[0]==c.notes[0]
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as app:
        register_owner(app)
        app.execute('SET LOCAL ROLE lumen_app')
        app.execute("SELECT set_config('lumen.user_id',%s,true)",(str(c.owner),))
        app.execute('SELECT lumen_lock_project_source(%s,\'note\',%s,1)',(c.projects[0],c.notes[0]))
    owners=[DataOwner(c.owner),*(DataOwner(c.owner,p) for p in c.projects)]
    for identity,owner in zip(c.files,owners):
        assert db.execute('SELECT data_owner FROM files WHERE id=%s',(identity,)).fetchone()[0]==owner
    assert set(db.execute('SELECT data_owner,project_id FROM events').fetchall())=={(owners[0],None),(None,c.projects[0])}
    for owner,project in ((owners[0],c.projects[0]),(DataOwner(None),None),(None,None)):
        with pytest.raises(CheckViolation):
            db.execute("INSERT INTO events(data_owner,project_id,kind,payload) VALUES(%s,%s,'invalid','{}')",(owner,project))
    # The real recursive Photos selector still follows the correct project tree.
    assert db.execute('SELECT lumen_photo_contains(%s,%s)',(owners[1],c.folders[1])).fetchone()[0]
    assert not db.execute('SELECT lumen_photo_contains(%s,%s)',(owners[2],c.folders[1])).fetchone()[0]
    with pytest.raises(ForeignKeyViolation):
        db.execute('UPDATE file_folders SET parent_id=%s WHERE id=%s',(c.folders[1],c.folders[2]))
    with pytest.raises(ForeignKeyViolation):
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(c.folders[1],c.files[2]))
    with pytest.raises(ForeignKeyViolation):
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c.editor,c.projects[1]),c.files[2]))
    with pytest.raises(UniqueViolation):
        db.execute("INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Same root')",(uuid4(),owners[1]))
    # A retained share still permits its explicit editor, without revealing other personal files.
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as app:
        register_owner(app)
        app.execute('SET LOCAL ROLE lumen_app')
        app.execute("SELECT set_config('lumen.user_id',%s,true)",(str(c.stranger),))
        assert app.execute("UPDATE files SET name='Shared edit' WHERE id=%s",(c.files[0],)).rowcount==1
    db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(c.projects[0],c.editor))
    assert visible_ids(c.editor,'documents')=={c.notes[2]}


def test_final_schema_has_37_concrete_owners_and_no_old_entity(isolated_database):
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
        assert db.execute("SELECT to_regclass('workspaces'),to_regclass('memberships'),to_regprocedure('lumen_role(uuid)')").fetchone()==(None,None,None)
        assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND column_name IN ('workspace_id','legacy_scope')").fetchone()[0]==0
        assert db.execute("""SELECT (SELECT count(*) FROM pg_constraint WHERE connamespace='public'::regnamespace AND conname LIKE '%workspace%')
            + (SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace AND relname LIKE '%workspace%')""").fetchone()[0]==0
        assert db.execute("""SELECT count(*) FROM pg_proc WHERE pronamespace='public'::regnamespace AND
            pg_get_functiondef(oid) ~ '\\m(workspace_id|workspaces|memberships|lumen_role|legacy_receipt_owner|legacy_create_owner|legacy_create_data_owner|legacy_recording_data_owner)\\M'""").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND column_name LIKE 'legacy%'").fetchone()[0]==0
        owners=db.execute("SELECT table_name,is_nullable FROM information_schema.columns JOIN information_schema.tables USING(table_schema,table_name) WHERE table_schema='public' AND table_type='BASE TABLE' AND column_name='data_owner'").fetchall()
        assert len(owners)==37  # 38 before migration 267 dropped routine_findings
        for table,nullable in owners:
            assert nullable==('YES' if table=='events' else 'NO')
            attrs=db.execute("SELECT attname,attgenerated FROM pg_attribute WHERE attrelid=%s::regclass AND attname IN ('owner_user_id','owner_project_id')",(table,)).fetchall()
            assert set(attrs)=={('owner_user_id','s'),('owner_project_id','s')}
        # 217 before migrations 256 and 258 dropped five tables with seven policies (initiative_work 3, initiative_proposals,
        # day_watch_looks, infrastructure_rounds, infrastructure_advisory_rounds one each) and 267 routine_findings with its one.
        # 210 with own_bookmarks of migration 280, 219 with the nine membership rules of the chats (282), 222 with the
        # three of their reactions (283), 225 with the three of their links (284), 227 with the two for changing and
        # taking back a message (288), 230 with the three of pinned messages (290), 233 with the three of meetings (293),
        # 235 with the two of the runs asked from a chat (297).
        # 322 dropped project_runs (2), code_flow_receipts (1) and the two project rules of the routines (230).
        # 315 added two restrictive reads when a conversation was deleted.
        # 370 added the three of the marks and the one that takes a project's record at a message back.
        extra=db.execute("SELECT tablename,cmd,permissive FROM pg_policies WHERE schemaname='public' AND policyname='conversation_visible'").fetchall()
        assert set(extra)=={('notifications','SELECT','RESTRICTIVE'),('project_collection_links','SELECT','RESTRICTIVE')}
        # Migration 319 adds thirteen read restrictions for shared infrastructure runs.
        expected_run_reads = {
            "visible_run": {"infrastructure_" + table for table in (
                "plans", "proposals", "findings", "desired_results", "states", "objects", "advisory_systems", "metrics"
            )},
            "visible_runs": {"infrastructure_incidents"},
            "visible_proposal": {"infrastructure_desired", "infrastructure_thresholds"},
            "shared_run_visible": {"notifications"},
            "shared_infrastructure_note": {"documents"},
        }
        run_reads = db.execute("""SELECT policyname, tablename, cmd, permissive FROM pg_policies
            WHERE schemaname='public' AND policyname=ANY(%s)""", (list(expected_run_reads),)).fetchall()
        assert set(run_reads) == {
            (policy, table, 'SELECT', 'RESTRICTIVE')
            for policy, tables in expected_run_reads.items() for table in tables
        }
        # Migration 323 can only narrow the existing event reads for the application role.
        candidates = db.execute("""SELECT tablename,cmd,permissive,roles::text FROM pg_policies
            WHERE schemaname='public' AND policyname='event_candidates'""").fetchall()
        assert candidates == [('events', 'SELECT', 'RESTRICTIVE', '{lumen_app}')]
        # 562 and 564 let the versions of a note and of a library entry go with what was deleted for good.
        assert db.execute("SELECT count(*) FROM pg_policies WHERE schemaname='public'").fetchone()[0] == 235 - 5 + 2 + 13 + 1 + 1 + 3 + 4 + 1 + 1 - 1 + 1 + 1 + 1 + 1 + 1 + 3 + 1 + 3 + 5 + 1+1+1 + 1  # 567: the mails still to be forgotten; 360: chat guests; 370: marks and the unlink rule; 410: taking back what a step made; 433: systems judged completely; 434: schedules are routines; 435: the sender lets a reference be read; 436: her own browser subscriptions; 441: her ended sign-ins; 449: the open questions of her services; 447: the Gmail records; 469: the three of the switch to be woken; 476: her own saved Git accesses; 490: the answers to a meeting; 530, 531, 532, 560: the six of photo moves and shared photo folders


@pytest.mark.parametrize('corruption',['private_member','duplicate_private','shared_role','unmapped_shared'])
def test_cutover_refuses_ambiguous_or_changed_permissions_before_writes(legacy_database,corruption):
    db=legacy_database
    c=seed_legacy(db)
    if corruption=='private_member':
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')",(c.scopes[0],c.stranger))
    elif corruption=='duplicate_private':
        duplicate=uuid4()
        db.execute("INSERT INTO workspaces VALUES(%s,'Duplicate',true,%s,now())",(duplicate,c.owner))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(duplicate,c.owner))
    elif corruption=='shared_role':
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",(c.projects[0],c.editor))
    else:
        db.execute('UPDATE project_collections SET legacy_scope=NULL WHERE id=%s',(c.projects[0],))
    with pytest.raises(psycopg.errors.RaiseException,match='exact owner/project/membership parity'):
        with db.transaction():
            cutover(db)
    assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND column_name='data_owner'").fetchone()[0]==0
    assert db.execute('SELECT storage_key FROM files WHERE id=%s',(c.files[0],)).fetchone()[0]==str(c.files[0])


def test_transaction_rollback_restores_original_entity_ids_and_rights(legacy_database):
    db=legacy_database
    c=seed_legacy(db)
    before=db.execute('SELECT * FROM memberships ORDER BY workspace_id,user_id').fetchall()
    with db.transaction(force_rollback=True):
        cutover(db)
        assert db.execute("SELECT to_regclass('workspaces')").fetchone()[0] is None
    assert db.execute('SELECT * FROM memberships ORDER BY workspace_id,user_id').fetchall()==before
    assert {row[0] for row in db.execute('SELECT id FROM files').fetchall()}==set(c.files)
    assert db.execute('SELECT workspace_id,storage_key FROM files WHERE id=%s',(c.files[0],)).fetchone()==(c.scopes[0],str(c.files[0]))


def test_contract_refuses_owner_drift_between_backfill_and_drop(legacy_database):
    from pathlib import Path
    db=legacy_database
    c=seed_legacy(db)
    migration_dir=Path(__file__).parents[1]/'server'/'migrations'
    with pytest.raises(psycopg.errors.RaiseException,match='row parity failed: files'):
        with db.transaction():
            db.execute((migration_dir/'158_ownership_cutover.sql').read_text())
            db.execute("UPDATE files SET data_owner=%s,name='Drifted' WHERE id=%s",(DataOwner(c.owner,c.projects[0]),c.files[0]))
            db.execute((migration_dir/'159_remove_workspace_entities.sql').read_text())
    assert db.execute('SELECT workspace_id,storage_key FROM files WHERE id=%s',(c.files[0],)).fetchone()==(c.scopes[0],str(c.files[0]))
    assert db.execute("SELECT count(*) FROM information_schema.columns WHERE table_schema='public' AND column_name='data_owner'").fetchone()[0]==0


def test_data_owner_lock_holds_actual_member_until_effect_finishes(legacy_database):
    db=legacy_database
    c=seed_legacy(db)
    with db.transaction():
        cutover(db)
    owner=DataOwner(c.owner,c.projects[0])
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as app:
        register_owner(app)
        app.execute('SET LOCAL ROLE lumen_app')
        app.execute("SELECT set_config('lumen.user_id',%s,true)",(str(c.reader),))
        app.execute('SELECT lumen_lock_data_owner(%s,false)',(owner,))
        with pytest.raises(InsufficientPrivilege):
            with app.transaction():
                app.execute('SELECT lumen_lock_data_owner(%s,true)',(owner,))
        db.execute("SET lock_timeout='100ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(c.projects[0],c.reader))
        db.execute("SET lock_timeout='0'")
    db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(c.projects[0],c.reader))
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as app:
        register_owner(app)
        app.execute('SET LOCAL ROLE lumen_app')
        app.execute("SELECT set_config('lumen.user_id',%s,true)",(str(c.reader),))
        with pytest.raises(InsufficientPrivilege):
            app.execute('SELECT lumen_lock_data_owner(%s,false)',(owner,))


def test_contract_hash_is_preserved_without_reauthorizing_retained_proof(legacy_database):
    db=legacy_database
    c=seed_legacy(db)
    task,device=uuid4(),uuid4()
    db.execute("INSERT INTO devices(id,user_id,name,token_hash) VALUES(%s,%s,'Synthetic device',%s)",(device,c.owner,str(device)))
    db.execute("""INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,idempotency_key,request_hash,
               tool_device_id,tools_enabled,conversation_id)
               VALUES(%s,%s,%s,'Kept task','Keep prompt','text_transform','kept-proof',%s,%s,false,%s)""",
               (task,c.scopes[0],c.owner,'a'*64,device,task))
    before=db.execute('SELECT lumen_desktop_text_contract(t) FROM tasks t WHERE id=%s',(task,)).fetchone()[0]
    assert before is not None
    db.execute("""INSERT INTO desktop_app_tasks(task_id,user_id,device_id,app,origin,session_hash,permissions_revision,contract_hash)
               VALUES(%s,%s,%s,'compose','https://test.invalid','retained-session',1,%s)""",(task,c.owner,device,before))
    with db.transaction():
        cutover(db)
    after=db.execute('SELECT lumen_desktop_text_contract(t) FROM tasks t WHERE id=%s',(task,)).fetchone()[0]
    assert after is not None and after==before
    assert db.execute('SELECT contract_hash FROM desktop_app_tasks WHERE task_id=%s',(task,)).fetchone()[0]==before
    assert db.execute('SELECT id,title,prompt FROM tasks WHERE id=%s',(task,)).fetchone()==(task,'Kept task','Keep prompt')
