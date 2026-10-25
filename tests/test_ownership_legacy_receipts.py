"""Old receipts keep their exact preimages while current authority still fences use."""
from contextlib import contextmanager
import os
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
import pytest

from server.data_ownership import DataOwner, register_owner
from test_ownership_migrations import legacy_database, seed_legacy, cutover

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
            'audio': {'recording': psycopg.types.json.Jsonb(db.execute('SELECT lumen_audio_recording(f) FROM files f WHERE id=%s',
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


@pytest.mark.parametrize('kind', KINDS)
def test_original_receipts_and_current_readers_survive_cutover(receipts, kind):
    db,c = receipts.db,receipts.c
    before = contract(db,c,kind)
    assert before is not None
    with actor_db(c.owner) as app:
        assert read(app,c,kind)
    original_pdf = db.execute('SELECT source,output,contract_hash FROM compose_pdf_jobs').fetchone()
    original_audio = db.execute('SELECT recording,contract_hash FROM audio_desktop_tasks').fetchone()
    with db.transaction():
        cutover(db)
    assert contract(db,c,kind) == before
    assert db.execute('SELECT legacy_receipt_owner FROM tasks WHERE id=%s',(c.tasks[kind],)).fetchone()[0] == c.scopes[0]
    assert db.execute('SELECT source,output,contract_hash FROM compose_pdf_jobs').fetchone() == original_pdf
    assert db.execute('SELECT recording,contract_hash FROM audio_desktop_tasks').fetchone() == original_audio
    with actor_db(c.owner) as app:
        assert read(app,c,kind)
    db.execute("UPDATE tasks SET prompt='Changed instruction' WHERE id=%s", (c.tasks[kind],))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege):
            read(app,c,kind)


def test_legacy_receipt_owner_cannot_be_forged_erased_or_reassigned(receipts):
    db,c = receipts.db,receipts.c
    with db.transaction():
        cutover(db)
    for field, value in (('legacy_receipt_owner',uuid4()),('legacy_receipt_owner',None),
                         ('data_owner',DataOwner(c.owner,c.projects[0]))):
        with actor_db(c.owner) as app:
            with pytest.raises(InsufficientPrivilege,match='immutable'):
                app.execute(sql.SQL('UPDATE tasks SET {}=%s WHERE id=%s').format(sql.Identifier(field)),
                            (value,c.tasks['desktop']))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='cannot be inserted'):
            app.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,idempotency_key,legacy_receipt_owner)
                VALUES(%s,%s,%s,'Forgery','Forgery',%s,%s)""",
                (uuid4(),DataOwner(c.owner),c.owner,str(uuid4()),c.scopes[0]))
    from server.jobs import public_task
    assert 'legacy_receipt_owner' not in public_task({'id':c.tasks['desktop'],'legacy_receipt_owner':c.scopes[0]})


def test_invalid_original_contract_is_not_given_legacy_provenance(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET prompt='Changed before cut' WHERE id=%s",(c.tasks['desktop'],))
    old = db.execute('SELECT contract_hash FROM desktop_app_tasks').fetchone()[0]
    with db.transaction():
        cutover(db)
    assert db.execute('SELECT legacy_receipt_owner FROM tasks WHERE id=%s',(c.tasks['desktop'],)).fetchone()[0] is None
    assert db.execute('SELECT contract_hash FROM desktop_app_tasks').fetchone()[0] == old
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='contract changed'):
            read(app,c,'desktop')


@pytest.mark.parametrize('kind', ('desktop','pdf'))
def test_retained_completed_receipt_still_requires_current_reader(receipts,kind):
    db,c = receipts.db,receipts.c
    with db.transaction():
        cutover(db)
    db.execute("UPDATE sessions SET expires=now()-interval '1 day' WHERE token_hash='current-reader'")
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='current browser session revoked'):
            read(app,c,kind)


@pytest.mark.parametrize('part', ('input','output'))
@pytest.mark.parametrize('change', ('bytes','owner'))
def test_legacy_pdf_keeps_exact_source_output_and_direct_owner_binding(receipts,part,change):
    db,c = receipts.db,receipts.c
    with db.transaction():
        cutover(db)
    identity = getattr(c,part)
    if change == 'bytes':
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('d'*64,identity))
    else:
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c.owner,c.projects[0]),identity))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='source or contract changed|output changed'):
            read(app,c,'pdf')


@pytest.mark.parametrize('change', ('bytes','owner','access'))
def test_legacy_audio_keeps_recording_bytes_owner_and_current_permissions(receipts,change):
    db,c = receipts.db,receipts.c
    with db.transaction():
        cutover(db)
    assert db.execute('SELECT legacy_recording_data_owner FROM audio_desktop_tasks').fetchone()[0] == DataOwner(c.editor,c.recording_project)
    if change == 'bytes':
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('d'*64,c.recording))
    elif change == 'owner':
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(DataOwner(c.owner),c.recording))
    else:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(c.recording_project,c.owner))
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='audio recording changed'):
            read(app,c,'audio')


def test_pending_legacy_pdf_can_finish_with_original_authority_after_cutover(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 hour' WHERE id=%s",(c.tasks['pdf'],))
    db.execute('UPDATE compose_pdf_jobs SET output_id=NULL,output=NULL,report=NULL')
    db.execute("UPDATE sessions SET expires=now()+interval '1 hour' WHERE token_hash='old-producer'")
    with db.transaction():
        cutover(db)
    output = uuid4()
    db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_key,purpose)
        VALUES(%s,%s,%s,'New output','application/pdf',3,%s,%s,%s,'task_result')""",
        (output,DataOwner(c.owner),c.owner,'d'*64,output,str(output)))
    with actor_db(c.owner) as app:
        assert app.execute("SELECT lumen_finish_compose_pdf_task(%s,%s,1,%s,'{}')",(c.tasks['pdf'],ORIGIN,output)).fetchone()[0]
    with actor_db(c.owner) as app:
        result = read(app,c,'pdf')
        assert result['output_id'] == str(output)
        assert result['output']['workspace_id'] == str(c.scopes[0])
        assert 'data_owner' not in result['output']


def test_pending_legacy_pdf_does_not_borrow_a_new_reader_as_execution_authority(receipts):
    db,c = receipts.db,receipts.c
    db.execute("UPDATE tasks SET state='queued' WHERE id=%s",(c.tasks['pdf'],))
    db.execute('UPDATE compose_pdf_jobs SET output_id=NULL,output=NULL,report=NULL')
    with db.transaction():
        cutover(db)
    with actor_db(c.owner) as app:
        assert read(app,c,'pdf')
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='PDF session revoked'):
            app.execute('SELECT lumen_lock_compose_pdf_task(%s,%s)',(c.tasks['pdf'],ORIGIN))


def test_unbound_old_tasks_keep_request_owner_but_new_tasks_cannot_claim_it(receipts):
    db,c = receipts.db,receipts.c
    old = task(db,c,'assistant')
    with db.transaction():
        cutover(db)
    assert db.execute('SELECT legacy_receipt_owner FROM tasks WHERE id=%s',(old,)).fetchone()[0] == c.scopes[0]
    new = uuid4()
    with actor_db(c.owner) as app:
        app.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,idempotency_key,request_hash,conversation_id)
            VALUES(%s,%s,%s,'New task','New instruction',%s,%s,%s)""",(new,DataOwner(c.owner),c.owner,str(new),'a'*64,new))
    assert db.execute('SELECT legacy_receipt_owner FROM tasks WHERE id=%s',(new,)).fetchone()[0] is None
    with actor_db(c.owner) as app:
        with pytest.raises(InsufficientPrivilege,match='immutable'):
            app.execute('UPDATE tasks SET legacy_receipt_owner=%s WHERE id=%s',(c.scopes[0],new))


def test_note_receipt_provenance_is_paired_immutable_and_unavailable_to_new_inserts(receipts):
    db,c = receipts.db,receipts.c
    operation = uuid4()
    db.execute('INSERT INTO note_receipts VALUES(%s,%s,%s,%s)',(c.owner,operation,'original-hash',c.notes[1]))
    with db.transaction():
        cutover(db)
    assert db.execute('''SELECT fingerprint,document_id,legacy_create_owner,legacy_create_data_owner
        FROM note_receipts WHERE operation_id=%s''',(operation,)).fetchone() == (
            'original-hash',c.notes[1],c.scopes[1],DataOwner(c.owner,c.projects[0]))
    for field,value in (('legacy_create_owner',None),('legacy_create_owner',uuid4()),
                        ('legacy_create_data_owner',DataOwner(c.owner))):
        with pytest.raises(InsufficientPrivilege,match='immutable'):
            db.execute(sql.SQL('UPDATE note_receipts SET {}=%s WHERE operation_id=%s').format(sql.Identifier(field)),
                       (value,operation))
    for legacy_owner,direct in ((c.scopes[1],None),(None,DataOwner(c.owner)),
                               (c.scopes[1],DataOwner(c.owner,c.projects[0]))):
        with actor_db(c.owner) as app:
            with pytest.raises(InsufficientPrivilege,match='cannot be inserted'):
                app.execute('''INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id,
                    legacy_create_owner,legacy_create_data_owner) VALUES(%s,%s,'new-hash',%s,%s,%s)''',
                    (c.owner,uuid4(),c.notes[0],legacy_owner,direct))
    new_operation = uuid4()
    with actor_db(c.owner) as app:
        app.execute('INSERT INTO note_receipts(user_id,operation_id,fingerprint,document_id) VALUES(%s,%s,%s,%s)',
                    (c.owner,new_operation,'new-hash',c.notes[0]))
    assert db.execute('SELECT legacy_create_owner,legacy_create_data_owner FROM note_receipts WHERE operation_id=%s',
                      (new_operation,)).fetchone() == (None,None)
