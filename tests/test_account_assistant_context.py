"""Account-wide retrieval retains RLS, AI consent and the output audience."""
from uuid import uuid4
from rust_tool_fixture import document_invoke, drive_tools as drive_tools
import pytest
from fastapi import HTTPException
from test_auth import account
from server.db import connection
from server.data_ownership import DataOwner
from server import assistant_tools, context, memory_retrieval

pytestmark = pytest.mark.usefixtures("isolated_database")


def legacy_content(owner, reader=None, *, kind="note", allowed=True, title="Cross source"):
    project, identity = uuid4(), uuid4()
    storage = DataOwner(owner['id'], project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,title,owner_id) VALUES(%s,'Shared source project',%s)", (project, owner['id']))
        if reader:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project, reader['id']))
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,ai_allowed,ai_override,confirmed) VALUES(%s,%s,%s,%s,%s,'Bounded source text',%s,%s,true)", (identity,storage,owner['id'],kind,title,allowed,allowed))
    return storage, identity


def task_for(user, storage=None):
    return dict(id=uuid4(), actor_id=user["id"], data_owner=storage or user["data_owner"], attachments=[], generation=1)


def test_shared_note_found_and_read_without_global_context_then_revocation():
    client, user = account()
    _, owner = account()
    _, stranger = account()
    storage, note = legacy_content(owner, user)
    _, blocked = legacy_content(owner, user, allowed=False)
    _, foreign = legacy_content(stranger)
    task = task_for(user)
    rows = document_invoke(task, "lumen_notes_search", {}, uuid4())
    assert [row["id"] for row in rows] == [str(note)]
    assert document_invoke(task,"lumen_notes_read",dict(id=str(note)),uuid4())["body"] == "Bounded source text"
    ref = dict(id=str(note),kind="note",revision=1)
    assert client.post("/api/context/preview",json=ref).json()["text"] == "Bounded source text"
    assert client.post("/api/context/preview",json={**ref,"revision":2}).status_code == 409
    for identity in (blocked,foreign):
        with pytest.raises(HTTPException):
            document_invoke(task,"lumen_notes_read",dict(id=str(identity)),uuid4())
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",(storage,user["id"]))
    assert client.post("/api/context/preview",json=ref).status_code == 404
    with pytest.raises(HTTPException):
        document_invoke(task,"lumen_notes_read",dict(id=str(note)),uuid4())


def test_output_audience_cannot_gain_access_from_account_wide_read():
    _, owner = account()
    _, reader = account()
    shared, shared_note = legacy_content(owner,reader)
    private, private_note = legacy_content(owner)
    with connection(owner["id"]) as db:
        assert context.sources(db,[str(shared_note)],destination=owner["data_owner"])
        assert context.sources(db,[str(shared_note)],destination=shared)
        with pytest.raises(HTTPException) as error:
            context.sources(db,[str(private_note)],destination=shared)
        assert error.value.status_code == 403
        with pytest.raises(HTTPException):
            context.prepare(db,[context.ContextRef(id=private_note,kind="note",revision=1,mode="copy")],destination=shared)
    with pytest.raises(HTTPException):
        document_invoke(task_for(owner,shared),"lumen_notes_read",dict(id=str(private_note)),uuid4())


def test_memory_retrieval_sees_all_allowed_sources_not_other_accounts(monkeypatch,tmp_path):
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    client,user=account()
    _,owner=account()
    _,stranger=account()
    storage, memory=legacy_content(owner,user,kind="memory")
    legacy_content(stranger,kind="memory")
    with connection(user["id"]) as db:
        rows=memory_retrieval.memories(db,"",browse=True)
        assert [row["id"] for row in rows] == [memory]
    prefs=client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences",json={**prefs,"enabled":False}).raise_for_status()
    with connection(user["id"]) as db:
        assert memory_retrieval.memories(db,"",browse=True)==[]
        with pytest.raises(HTTPException):
            context.sources(db,[str(memory)])


def test_current_source_receipts_reject_revoked_ai_consent():
    _,user=account()
    _,owner=account()
    _,note=legacy_content(owner,user)
    receipt=dict(name="lumen_notes_read",state="completed",sources=[str(note)],source_revisions={str(note):1})
    with connection(user["id"]) as db:
        assert assistant_tools.checked_sources(db,receipt,user["data_owner"])
    with connection() as db:
        db.execute("UPDATE documents SET ai_override=false,revision=revision+1 WHERE id=%s",(note,))
    with connection(user["id"]) as db:
        with pytest.raises(HTTPException):
            assistant_tools.checked_sources(db,receipt,user["data_owner"])


def test_public_context_and_tool_catalogue_have_no_workspace_contract():
    client,user=account()
    schema=client.get("/openapi.json").json()
    for path in ("/api/context/preview","/api/assistant/tools","/api/provider/models","/api/provider/setup","/api/memory/search-status"):
        for method,operation in schema["paths"][path].items():
            assert "workspace" not in {p["name"] for p in operation.get("parameters",[])}
    catalogue=client.get("/api/assistant/tools")
    assert catalogue.status_code == 200,catalogue.text
    for tool in catalogue.json():
        assert "workspace" not in tool["description"].lower()
        assert not {"workspace","workspace_id"} & tool["inputSchema"]["properties"].keys()


def test_proposal_mutates_actual_note_and_rechecks_write_access():
    client,user=account()
    _,owner=account()
    storage,note=legacy_content(owner,user)
    task=client.post('/api/tasks',json=dict(prompt='Edit selected note',idempotency_key=str(uuid4()))).json()
    body=dict(document_id=str(note),document_revision=1,title='Reviewed edit',body='New content',manual_review=True)
    path='/api/tasks/'+task['id']+'/proposals'
    assert client.post(path,json=body).status_code==403
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",(storage,user['id']))
    proposal=client.post(path,json=body)
    assert proposal.status_code==200,proposal.text
    assert 'workspace_id' not in proposal.json()
    approval='/api/proposals/'+proposal.json()['id']+'/approve'
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",(storage,user['id']))
    assert client.post(approval).status_code==403
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",(storage,user['id']))
    result=client.post(approval)
    assert result.status_code==200,result.text
    assert result.json()['body']=='New content'
    with connection() as db:
        row=db.execute('SELECT data_owner,revision FROM documents WHERE id=%s',(note,)).fetchone()
        assert row['data_owner']==storage and row['revision']==2
    undone=client.post('/api/proposals/'+proposal.json()['id']+'/undo')
    assert undone.status_code==200,undone.text
    assert undone.json()['body']=='Bounded source text'


def test_routine_sources_and_edit_are_bound_to_resource_not_global_selection():
    client,user=account()
    _,owner=account()
    storage,note=legacy_content(owner,user)
    body=dict(name='Review source',kind='assistant',source_ids=[str(note)])
    preview=client.post('/api/routines/preview',json=body)
    assert preview.status_code==200,preview.text
    assert 'workspace_id' not in preview.json()
    result=client.post('/api/routines',json=body)
    assert result.status_code==200,result.text
    routine=result.json()
    assert 'workspace_id' not in routine and routine['can_write']
    assert client.post('/api/routines',json={**body,'workspace_id':str(storage)}).status_code==422
    with connection() as db:
        assert db.execute('SELECT data_owner FROM routines WHERE id=%s',(routine['id'],)).fetchone()['data_owner']==user['data_owner']
    changed=client.put('/api/routines/'+routine['id'],json={**body,'name':'Reviewed','revision':routine['revision']})
    assert changed.status_code==200,changed.text
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s',(storage,user['id']))
    assert client.post('/api/routines/preview',json=body).status_code==403


def test_collection_consent_resolves_selected_document_and_never_falls_back():
    client,user=account()
    _,owner=account()
    storage,note=legacy_content(owner,user)
    body=dict(collection='Cross',allowed=True,revision=0)
    route='/api/knowledge-permissions?document_id='+str(note)
    assert client.get(route).status_code==200
    assert client.put(route,json=body).status_code==403
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='manager' WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s",(storage,user['id']))
    saved=client.put(route,json=body)
    assert saved.status_code==200,saved.text
    with connection() as db:
        rows=db.execute('SELECT data_owner FROM knowledge_permissions WHERE collection=%s',('Cross',)).fetchall()
        assert [row['data_owner'] for row in rows]==[storage]
    assert client.put('/api/knowledge-permissions?document_id='+str(uuid4()),json=body).status_code==404
    assert client.get('/api/knowledge-permissions').json()==[]


def test_metadata_receipts_recheck_resource_visibility():
    _,user=account()
    _,owner=account()
    storage,_=legacy_content(owner,user)
    task_id=uuid4()
    with connection() as db:
        db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Shared','Test',%s,'fixture',%s)",(task_id,storage,owner['id'],str(uuid4()),task_id))
    refs={'task:'+str(task_id):True}
    with connection(user['id']) as db:
        assistant_tools.checked_sources(db,dict(name="lumen_tasks_list",state="completed",sources=[],source_revisions=refs),user['data_owner'])
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s',(storage,user['id']))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException):
            assistant_tools.checked_sources(db,dict(name="lumen_tasks_list",state="completed",sources=[],source_revisions=refs),user['data_owner'])


def test_memory_review_batch_preserves_other_content_on_read_only_target():
    client,user=account()
    _,owner=account()
    shared,readonly=legacy_content(owner,user,kind='memory')
    own,editable=legacy_content(user,kind='memory')
    with connection() as db:
        db.execute('UPDATE documents SET confirmed=false WHERE id=ANY(%s)',([readonly,editable],))
    review=client.get('/api/memory/review').json()
    assert [row['id'] for row in review['items']]==[str(editable)]
    result=client.post('/api/memory/permissions',json=dict(confirmed=True,items=[dict(id=str(i),revision=1) for i in (editable,readonly)]))
    assert result.status_code==409,result.text
    with connection() as db:
        assert not any(row['confirmed'] for row in db.execute('SELECT confirmed FROM documents WHERE id=ANY(%s)',([readonly,editable],)).fetchall())
    result=client.post('/api/memory/permissions',json=dict(confirmed=True,items=[dict(id=str(editable),revision=1)]))
    assert result.status_code==200,result.text


@pytest.mark.parametrize("share_after_proposal", [False, True])
def test_shared_note_edit_needs_current_publication_preview(share_after_proposal):
    from server.proposals import finish

    client, user = account()
    _, reader = account()
    storage, note = legacy_content(user, None if share_after_proposal else reader)
    with connection() as db:
        db.execute("INSERT INTO knowledge_permissions(data_owner,collection,allowed,edit_notes,updated_by) VALUES(%s,'Work',true,true,%s)", (storage, user['id']))
    with connection() as db:
        db.execute("UPDATE documents SET note_path='Work/Shared.md' WHERE id=%s", (note,))
    response = client.post('/api/tasks', json=dict(prompt='Private source for an edit', idempotency_key=str(uuid4())))
    response.raise_for_status()
    task_id = response.json()['id']
    path = '/api/tasks/' + task_id + '/proposals'
    body = dict(document_id=str(note), document_revision=1, title='Shared note', body='Private conversation content')
    response = client.post(path, json=body)
    response.raise_for_status()
    proposal = response.json()
    if share_after_proposal:
        assert not proposal['before'].get('review', {}).get('audience_expanded')
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES((%s::lumen_data_owner).project_id,%s,'reader')", (storage, reader['id']))
    else:
        assert proposal['before']['review']['manual']
        assert proposal['before']['review']['audience_expanded']
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='completed' WHERE id=%s RETURNING *", (task_id,)).fetchone()
    finish(task)
    assert client.get('/api/documents/' + str(note)).json()['body'] == 'Bounded source text'
    assert client.get(path).json()[0]['state'] == 'pending'
    response = client.post('/api/proposals/' + proposal['id'] + '/approve')
    if share_after_proposal:
        assert response.status_code == 409, response.text
        response = client.post(path, json=body)
        response.raise_for_status()
        assert response.json()['before']['review']['audience_expanded']
        response = client.post('/api/proposals/' + response.json()['id'] + '/approve')
    assert response.status_code == 200, response.text
    assert response.json()['body'] == body['body']


def test_automatic_learning_never_publishes_private_correction(monkeypatch):
    from server.memory_learner import learn
    from test_memory_learner import completed, submit

    client, user = account()
    _, reader = account()
    _, memory = legacy_content(user, reader, kind='memory')
    with connection() as db:
        db.execute("UPDATE documents SET memory_meta='{\"automatic\":true}' WHERE id=%s", (memory,))
    settings = client.get('/api/memory/preferences').json()
    client.put('/api/memory/preferences', json=dict(settings, enabled=True, learn=True, automatic=True)).raise_for_status()
    item = dict(path=str(memory), title='Shared preference', text='My private preference', evidence='private preference', kind='preference', scope='global', correction=True)
    monkeypatch.setattr('server.engine.respond', lambda task, *args: submit(task, [item]))
    task = completed(client, user, 'Remember my private preference')
    learn(task)
    assert client.get('/api/documents/' + str(memory)).json()['body'] == 'Bounded source text'
    pending = client.get('/api/tasks/' + str(task['id']) + '/proposals').json()
    assert len(pending) == 1 and pending[0]['state'] == 'pending'
    assert pending[0]['before']['review']['audience_expanded']
    assert client.get('/api/memory/learning-status').json()['state'] == 'completed'


@pytest.mark.usefixtures("drive_tools")
def test_shared_search_filters_private_candidates_before_pagination():
    _, user = account()
    _, reader = account()
    shared, first = legacy_content(user, reader)
    private, _ = legacy_content(user)
    second, shared_task, shared_routine = uuid4(), uuid4(), uuid4()
    shared_memory = uuid4()
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,ai_override,confirmed) VALUES(%s,%s,%s,'note','Second','Bounded source text',true,true),(%s,%s,%s,'memory','Shared memory','Bounded source text',true,true)", (second, shared, user['id'], shared_memory, shared, user['id']))
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed) VALUES(%s,%s,%s,'memory','Private memory','Bounded source text',true)", (uuid4(), private, user['id']))
        for storage, count in ((shared, 1), (private, 55)):
            for _ in range(count):
                identity = shared_task if storage == shared else uuid4()
                db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Candidate','Test',%s,'fixture',%s)", (identity, storage, user['id'], str(identity), identity))
        for storage in (shared, private):
            identity = shared_routine if storage == shared else uuid4()
            db.execute("INSERT INTO routines(id,data_owner,name,kind,user_id,prompt,trigger,interval_minutes,cron,timezone) VALUES(%s,%s,'Candidate','assistant',%s,'','schedule',60,'0 9 * * *','Europe/Zurich')", (identity, storage, user['id']))
    with connection(user['id']) as db:
        first_page = memory_retrieval.notes(db, '', browse=True, limit=1, destination=shared)
        second_page = memory_retrieval.notes(db, '', browse=True, limit=1, offset=1, destination=shared)
        assert {row['id'] for row in first_page + second_page} == {first, second}
        assert memory_retrieval.notes(db, '', browse=True, offset=2, destination=shared) == []
        assert [row['id'] for row in memory_retrieval.memories(db, '', browse=True, destination=shared)] == [shared_memory]
    task = task_for(user, shared)
    assert [row['id'] for row in document_invoke(task, 'lumen_routines_list', {}, uuid4())] == [str(shared_routine)]
    assert [row['id'] for row in assistant_tools.invoke(task, 'lumen_tasks_list', {}, uuid4()) if row['id'] != str(task['id'])] == [str(shared_task)]


@pytest.mark.usefixtures("isolated_database", "drive_tools")
def test_household_receipts_recheck_linked_file_access():
    _, user = account()
    _, owner = account()
    shared, _ = legacy_content(owner, user)
    file_id, household_id = uuid4(), uuid4()
    with connection() as db:
        db.execute("INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256) VALUES(%s,%s,%s,%s,'Linked evidence','text/plain',0,%s)", (file_id,file_id,shared,owner['id'],'0'*64))
        db.execute("INSERT INTO household(id,data_owner,kind,title,file_ids) VALUES(%s,%s,'contract','Own entry',%s)", (household_id,user['data_owner'],[file_id]))
    task = task_for(user)
    result = document_invoke(task, 'lumen_household_list', {})
    with connection(user['id']) as db:
        references = assistant_tools.result_sources(db, task, 'lumen_household_list', {}, result)
        assert set(references) == {'household:' + str(household_id), 'file:' + str(file_id)}
        receipt = dict(name="lumen_household_list",state="completed",sources=[], source_revisions=references)
        assistant_tools.checked_sources(db, receipt, task['data_owner'])
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=(%s::lumen_data_owner).project_id AND user_id=%s', (shared,user['id']))
    with connection(user['id']) as db:
        assert db.execute('SELECT id FROM household WHERE id=%s', (household_id,)).fetchone()
        with pytest.raises(HTTPException):
            assistant_tools.checked_sources(db, receipt, task['data_owner'])
