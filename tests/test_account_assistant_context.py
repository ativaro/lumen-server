"""Account-wide retrieval retains RLS, AI consent and the output audience."""
from uuid import uuid4
from rust_tool_fixture import document_invoke, drive_tools as drive_tools
import pytest
from fastapi import HTTPException
from test_auth import account
from database import connection
from database import DataOwner
import tool_dispatch as assistant_tools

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
