"""Receipts bound before the cutover stay readable once their old owner provenance is removed."""
from contextlib import contextmanager
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb
import pytest

from database import DataOwner, register_owner
from test_ownership_migrations import legacy_database, seed_legacy, cutover

MIGRATIONS = Path(__file__).parents[1] / 'server' / 'migrations'
REMOVAL = MIGRATIONS / '194_no_workspaces_receipt_owner.sql'

ORIGIN = 'https://test.invalid'
KINDS = ('desktop', 'plan', 'tool', 'code_project', 'project_chat', 'audio', 'pdf')


@contextmanager
def actor_db(actor):
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
        register_owner(db)
        db.execute('SET LOCAL ROLE lumen_app')
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(actor),))
        yield db


def task(db, c, kind, *, tools=False, key=None, device=True, recording=None):
    identity = uuid4()
    db.execute("""INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,idempotency_key,
        request_hash,tool_device_id,tools_enabled,conversation_id,media_file,state,result)
        VALUES(%s,%s,%s,'Original task','Original instruction',%s,%s,%s,%s,%s,%s,%s,'completed','Kept result')""",
        (identity,c.scopes[0],c.owner,kind,key or str(identity),'a'*64,
         c.device if device else None,tools,identity,recording))
    return identity


def file(db, c, *, purpose='context', owner=None, mime='application/pdf'):
    identity = uuid4()
    db.execute("""INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,storage_key,purpose)
        VALUES(%s,%s,%s,%s,%s,3,%s,%s,%s,%s)""",
        (identity,owner or c.scopes[0],c.owner,str(identity),mime,'b'*64,identity,str(identity),purpose))
    return identity


def contract(db, c, kind):
    if kind == 'code_project':
        return db.execute('''SELECT lumen_code_project_contract(r,t,e) FROM code_project_runs r
            JOIN tasks t ON t.id=r.task_id JOIN code_library e ON e.id=r.entry_id WHERE r.id=%s''',
            (c.run,)).fetchone()[0]
    if kind == 'pdf':
        return db.execute('''SELECT lumen_compose_pdf_contract(t,f,p.options) FROM compose_pdf_jobs p
            JOIN tasks t ON t.id=p.task_id JOIN files f ON f.id=p.input_id WHERE t.id=%s''',
            (c.tasks[kind],)).fetchone()[0]
    function = {'desktop':'lumen_desktop_text_contract','plan':'lumen_desktop_text_contract',
                'tool':'lumen_code_tool_contract','project_chat':'lumen_project_chat_contract',
                'audio':'lumen_audio_contract'}[kind]
    return db.execute(sql.SQL('SELECT {}(t) FROM tasks t WHERE id=%s').format(sql.Identifier(function)),
                      (c.tasks[kind],)).fetchone()[0]


def read(db, c, kind):
    identity = c.tasks[kind]
    if kind == 'desktop':
        return db.execute("SELECT lumen_lock_desktop_task_result(%s,%s,'browser',NULL,'current-reader','tasks')",
                          (identity,ORIGIN)).fetchone()[0]
    if kind == 'pdf':
        return db.execute("SELECT lumen_read_compose_pdf_task(%s,%s,'browser',NULL,'current-reader','tasks')",
                          (identity,ORIGIN)).fetchone()[0]
    if kind == 'project_chat':
        return db.execute('SELECT lumen_lock_project_chat_task(%s,%s)',(identity,ORIGIN)).fetchone()[0]
    function = {'plan':'lumen_lock_code_plan_task','tool':'lumen_lock_code_tool_task',
                'code_project':'lumen_lock_code_project_origin','audio':'lumen_audio_task'}[kind]
    return db.execute(sql.SQL('SELECT {}(%s)').format(sql.Identifier(function)),
                      (c.run if kind == 'code_project' else identity,)).fetchone()[0]


@pytest.fixture
def receipts(legacy_database):
    db = legacy_database
    c = seed_legacy(db)
    c.device, c.run = uuid4(), uuid4()
    db.execute("""INSERT INTO devices(id,user_id,name,token_hash,capabilities)
        VALUES(%s,%s,'Synthetic device',%s,ARRAY['tasks','artifacts','code','projects','media'])""",
        (c.device,c.owner,str(c.device)))
    db.execute("""INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES
        ('old-producer',%s,'old-producer',now()-interval '1 day'),
        ('current-reader',%s,'current-reader',now()+interval '1 day')""", (c.owner,c.owner))
    # A recording can be read from a real project owned by another account.
    c.recording_scope, c.recording_project = uuid4(), uuid4()
    db.execute("INSERT INTO workspaces VALUES(%s,'Old shared recording',false,%s,now())",
               (c.recording_scope,c.editor))
    db.execute("INSERT INTO project_collections(id,owner_id,title,legacy_scope) VALUES(%s,%s,'Actual recording project',%s)",
               (c.recording_project,c.editor,c.recording_scope))
    for actor, role in ((c.editor,'manager'),(c.owner,'reader')):
        db.execute('INSERT INTO memberships VALUES(%s,%s,%s)', (c.recording_scope,actor,role))
        db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)', (c.recording_project,actor,role))
    c.recording = file(db,c,purpose='user',owner=c.recording_scope,mime='audio/wav')
    c.input, c.output = file(db,c), file(db,c,purpose='task_result')
    c.tool, c.entry = uuid4(), uuid4()
    for identity, kind in ((c.tool,'tool'),(c.entry,'code')):
        db.execute("INSERT INTO code_library(id,owner_id,kind,title) VALUES(%s,%s,%s,'Original definition')",
                   (identity,c.owner,kind))
    c.tasks = {
        'desktop':task(db,c,'text_transform'),
        'plan':task(db,c,'text_transform',key='code-plan:'+str(uuid4())),
        'tool':task(db,c,'assistant',tools=True,key='code:'+str(c.tool)+':original'),
        'code_project':task(db,c,'assistant',key='coding:'+str(c.run)),
        'project_chat':task(db,c,'assistant',tools=True,key='project-chat:'+str(uuid4())),
        'audio':task(db,c,'transcription',recording=c.recording),
        'pdf':task(db,c,'compose_pdf',device=False),
    }
    db.execute("INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,'{}')",(c.entry,c.owner))
    db.execute("""INSERT INTO code_project_runs(id,entry_id,owner_id,task_id,generation,entry_revision,
        repo_revision,idempotency_key,request_hash,base_snapshot,state)
        VALUES(%s,%s,%s,%s,1,1,1,'original',%s,'{}','completed')""",
        (c.run,c.entry,c.owner,c.tasks['code_project'],'c'*64))
    db.execute("INSERT INTO project_chat_contexts VALUES(%s,%s,1,'{}','[]',false)",
               (c.tasks['project_chat'],c.projects[0]))
    for kind, table in (('desktop','desktop_app_tasks'),('plan','code_plan_tasks'),
                        ('tool','code_tool_tasks'),('project_chat','project_app_tasks'),('audio','audio_desktop_tasks')):
        digest = contract(db,c,kind)
        assert digest is not None
        columns = ['task_id','user_id','device_id','permissions_revision','contract_hash']
        values = [c.tasks[kind],c.owner,c.device,1,digest]
        extra = {
            'desktop': {'app':'compose','origin':ORIGIN,'session_hash':'old-producer'},
            'tool': {'entry_id':c.tool,'entry_revision':1},
            'project_chat': {'origin':ORIGIN},
            'audio': {'recording': Jsonb(db.execute('SELECT lumen_audio_recording(f) FROM files f WHERE id=%s',
                                                                    (c.recording,)).fetchone()[0])},
        }.get(kind,{})
        columns.extend(extra)
        values.extend(extra.values())
        db.execute(sql.SQL('INSERT INTO {}({}) VALUES({})').format(sql.Identifier(table),
            sql.SQL(',').join(map(sql.Identifier,columns)),sql.SQL(',').join(sql.Placeholder() for _ in values)),values)
    db.execute('INSERT INTO code_project_origins VALUES(%s,%s,%s,%s,1,%s)',
               (c.run,c.tasks['code_project'],c.owner,c.device,contract(db,c,'code_project')))
    db.execute("""INSERT INTO compose_pdf_jobs(task_id,user_id,input_id,source,options,session_hash,
        origin,contract_hash,output_id,output,report)
        SELECT t.id,%s,f.id,to_jsonb(f),o,'old-producer',%s,lumen_compose_pdf_contract(t,f,o),
               output.id,to_jsonb(output),'{}'::jsonb
        FROM tasks t,files f,files output,
             (SELECT '{"mode":"correct","language":"","style":""}'::jsonb o) opts
        WHERE t.id=%s AND f.id=%s AND output.id=%s""",
        (c.owner,ORIGIN,c.tasks['pdf'],c.input,c.output))
    return SimpleNamespace(db=db,c=c)


def upgrade(db, before_later=None):
    """The cutover rows as 158 left them, then every later migration in order, as on Production."""
    with db.transaction():
        cutover(db)
        # 162 refuses to start before the separately approved retirement of the old Code projects.
        for table in ('code_project_origins','code_project_runs','code_project_repos'):
            db.execute(sql.SQL('DELETE FROM {}').format(sql.Identifier(table)))
        if before_later:
            before_later()
        for path in sorted(MIGRATIONS.glob('*.sql')):
            if path.name[:3] > '159':
                db.execute(path.read_text())
                db.execute('INSERT INTO schema_migrations VALUES(%s) ON CONFLICT DO NOTHING', (path.name,))


def bindings(db):
    rows = {}
    for table in ('desktop_app_tasks','code_plan_tasks','code_tool_tasks','project_app_tasks','audio_desktop_tasks','compose_pdf_jobs'):
        rows[table] = db.execute(sql.SQL('SELECT to_jsonb(b) FROM {} b ORDER BY task_id').format(sql.Identifier(table))).fetchall()
    rows['drive_uploads'] = db.execute('SELECT id,metadata FROM drive_uploads ORDER BY id').fetchall()
    rows['note_receipts'] = db.execute('SELECT to_jsonb(r) FROM note_receipts r ORDER BY operation_id').fetchall()
    return rows


def assert_no_owner_provenance(db):
    assert db.execute("""SELECT table_name||'.'||column_name FROM information_schema.columns
        WHERE table_schema='public' AND (column_name ~* 'workspace|legacy')""").fetchall() == []
    assert db.execute("""SELECT p.oid::regprocedure::text FROM pg_proc p WHERE p.pronamespace='public'::regnamespace
        AND p.prosrc ~* 'workspace|legacy_(receipt|create|recording)'""").fetchall() == []
    assert db.execute("SELECT tgname FROM pg_trigger WHERE tgname IN ('keep_receipt_owner','keep_note_receipt_owner')").fetchall() == []
    assert db.execute("SELECT count(*) FROM compose_pdf_jobs WHERE source ? 'workspace_id' OR output ? 'workspace_id'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM drive_uploads WHERE metadata ?| ARRAY['workspace','workspace_id']").fetchone()[0] == 0


@pytest.mark.parametrize('kind', [kind for kind in KINDS if kind != 'code_project'])
def test_bound_receipts_stay_readable_after_owner_provenance_is_removed(receipts, kind):
    db,c = receipts.db,receipts.c
    before = contract(db,c,kind)
    assert before is not None
    with actor_db(c.owner) as app:
        assert read(app,c,kind)
    upgrade(db)
    assert_no_owner_provenance(db)
    after = contract(db,c,kind)
    assert after is not None and after != before
    with actor_db(c.owner) as app:
        assert read(app,c,kind)
    pdf = db.execute("""SELECT p.source=to_jsonb(i)-'taken',p.output=to_jsonb(o)-'taken' FROM compose_pdf_jobs p
        JOIN files i ON i.id=p.input_id JOIN files o ON o.id=p.output_id""").fetchone()
    assert pdf == (True,True)
    # A column a later version adds to files is none of a receipt's business.
    db.execute("ALTER TABLE files ADD COLUMN from_a_later_version text DEFAULT 'set'")
    with actor_db(c.owner) as app:
        assert read(app,c,kind)
    assert db.execute('SELECT a.recording=lumen_audio_recording(f) FROM audio_desktop_tasks a JOIN files f ON f.id=%s',
                      (c.recording,)).fetchone()[0]
    db.execute("UPDATE tasks SET prompt='Changed instruction' WHERE id=%s", (c.tasks[kind],))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege):
            read(app,c,kind)


def test_removal_is_idempotent(receipts):
    db,c = receipts.db,receipts.c
    upgrade(db)
    first = bindings(db)
    with db.transaction():
        db.execute(REMOVAL.read_text())
        # It brings its own, older receipt function along; the later one follows it, as on every upgrade.
        db.execute((MIGRATIONS / '510_receipt_columns.sql').read_text())
    assert bindings(db) == first
    with actor_db(c.owner) as app:
        assert read(app,c,'pdf') and read(app,c,'audio')


def test_removal_is_a_no_op_on_a_database_without_legacy_rows(isolated_database):
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL']) as db:
        register_owner(db)
        before = bindings(db)
        db.execute(REMOVAL.read_text())
        assert bindings(db) == before
        assert_no_owner_provenance(db)


def test_invalid_original_contract_is_not_made_valid(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET prompt='Changed before cut' WHERE id=%s",(c.tasks['desktop'],))
    old = db.execute('SELECT contract_hash FROM desktop_app_tasks').fetchone()[0]
    upgrade(db)
    assert db.execute('SELECT contract_hash FROM desktop_app_tasks').fetchone()[0] == old
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='contract changed'):
            read(app,c,'desktop')


def test_binding_changed_after_the_cutover_is_not_made_valid(receipts):
    db,c = receipts.db,receipts.c
    upgrade(db, lambda: db.execute("UPDATE tasks SET prompt='Changed after cut' WHERE id=%s",(c.tasks['tool'],)))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege):
            read(app,c,'tool')


@pytest.mark.parametrize('kind', ('desktop','pdf'))
def test_retained_completed_receipt_still_requires_current_reader(receipts,kind):
    db,c = receipts.db,receipts.c
    upgrade(db)
    db.execute("UPDATE sessions SET expires=now()-interval '1 day' WHERE token_hash='current-reader'")
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='current browser session revoked'):
            read(app,c,kind)


@pytest.mark.parametrize('part', ('input','output'))
@pytest.mark.parametrize('change', ('bytes','owner'))
def test_pdf_keeps_exact_source_output_and_owner_binding(receipts,part,change):
    db,c = receipts.db,receipts.c
    upgrade(db)
    identity = getattr(c,part)
    if change == 'bytes':
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('d'*64,identity))
    else:
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c.owner,c.projects[0]),identity))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='source or contract changed|output changed'):
            read(app,c,'pdf')


@pytest.mark.parametrize('change', ('bytes','owner','access'))
def test_audio_keeps_recording_bytes_owner_and_current_permissions(receipts,change):
    db,c = receipts.db,receipts.c
    upgrade(db)
    if change == 'bytes':
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('d'*64,c.recording))
    elif change == 'owner':
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c.owner),c.recording))
    else:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(c.recording_project,c.owner))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='audio recording changed'):
            read(app,c,'audio')


def test_pending_pdf_can_finish_with_original_authority_after_removal(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 hour' WHERE id=%s",(c.tasks['pdf'],))
    db.execute('UPDATE compose_pdf_jobs SET output_id=NULL,output=NULL,report=NULL')
    db.execute("UPDATE sessions SET expires=now()+interval '1 hour' WHERE token_hash='old-producer'")
    upgrade(db)
    output = uuid4()
    db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_key,purpose)
        VALUES(%s,%s,%s,'New output','application/pdf',3,%s,%s,%s,'task_result')""",
        (output,DataOwner(c.owner),c.owner,'d'*64,output,str(output)))
    with actor_db(c.owner) as app:
        assert app.execute("SELECT lumen_finish_compose_pdf_task(%s,%s,1,%s,'{}')",(c.tasks['pdf'],ORIGIN,output)).fetchone()[0]
    with actor_db(c.owner) as app:
        result = read(app,c,'pdf')
        assert result['output_id'] == str(output) and 'workspace_id' not in result['output']
    assert db.execute("SELECT p.output=to_jsonb(f)-'taken' FROM compose_pdf_jobs p JOIN files f ON f.id=p.output_id").fetchone()[0]


def test_pending_pdf_does_not_borrow_a_new_reader_as_execution_authority(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET state='queued' WHERE id=%s",(c.tasks['pdf'],))
    db.execute('UPDATE compose_pdf_jobs SET output_id=NULL,output=NULL,report=NULL')
    upgrade(db)
    with actor_db(c.owner) as app:
        assert read(app,c,'pdf')
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='PDF session revoked'):
            app.execute('SELECT lumen_lock_compose_pdf_task(%s,%s)',(c.tasks['pdf'],ORIGIN))


def test_note_receipt_and_upload_rows_keep_everything_but_the_old_owner(receipts):
    db,c = receipts.db,receipts.c
    operation, upload, request = uuid4(), uuid4(), uuid4()
    db.execute('INSERT INTO note_receipts VALUES(%s,%s,%s,%s)',(c.owner,operation,'original-hash',c.notes[1]))
    metadata = dict(name='old.txt',size=3,sha256='b'*64,mime='text/plain',folder=None,replaces=None,revision=None,
                    request_id=str(request))
    def old_upload():
        db.execute("""INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,metadata)
            VALUES(%s,%s,%s,%s,3,1,%s)""",(upload,c.owner,c.owner,DataOwner(c.owner),
            Jsonb({**metadata,'workspace':str(c.scopes[0]),'workspace_id':str(c.scopes[0])})))
    upgrade(db, old_upload)
    assert_no_owner_provenance(db)
    assert db.execute('SELECT fingerprint,document_id FROM note_receipts WHERE operation_id=%s',(operation,)).fetchone() == (
        'original-hash',c.notes[1])
    assert db.execute('SELECT metadata,received,data_owner FROM drive_uploads WHERE id=%s',(upload,)).fetchone() == (
        metadata,1,DataOwner(c.owner))
    with actor_db(c.owner) as app:
        app.execute('INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id) VALUES(%s,%s,%s,%s)',
                    (c.owner,uuid4(),'new-hash',c.notes[0]))
        new = uuid4()
        app.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,idempotency_key,request_hash,conversation_id)
            VALUES(%s,%s,%s,'New task','New instruction',%s,%s,%s)""",(new,DataOwner(c.owner),c.owner,str(new),'a'*64,new))
