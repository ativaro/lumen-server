from uuid import uuid4
import pytest
from fastapi import HTTPException
from server import assistant_tools as tools, project_chat
import native_worker as task_execution
from server.db import connection
from test_project_chat import setup,raw
from test_auth import account


@pytest.mark.parametrize('purpose',['analysis','research'])
@pytest.mark.parametrize('selected',[False,True])
def test_result_retains_purpose_selection_and_becomes_project_source(isolated_database,monkeypatch,purpose,selected):
    client,user,p,note=setup();root='/api/project-collections/'+p['id']
    ref=dict(id=note['id'],kind='note',revision=1)
    body=dict(request_id=str(uuid4()),revision=p['revision'],question='Compare the measured evidence',project_chat=True,purpose=purpose,sources=[ref] if selected else [])
    response=client.post(root+'/questions',json=body);assert response.status_code==200,response.text
    first=response.json()['task'];assert first['project_context']['purpose']==purpose
    replay=client.post(root+'/questions',json=body);assert replay.status_code==200 and replay.json()['task']['id']==first['id']
    assert client.post(root+'/questions',json={**body,'purpose':'conversation'}).status_code==409
    task=raw(first['id']);names={row['name'] for row in tools.catalogue(task)}
    assert ('lumen_web_search' in names)==(purpose=='research')
    assert ('lumen_web_read' in names)==(purpose=='research')
    for name in ('lumen_files_read','lumen_notes_search','lumen_vault_entries'):
        with pytest.raises(HTTPException):project_chat.guard(task,name)
    monkeypatch.setattr('native_worker.respond',lambda *args:'Comparison of the selected source, version 1.');monkeypatch.setattr('native_worker.run',lambda *args:'Comparison of the selected source, version 1.')
    task_execution.execute(first['id'])
    saved=client.get('/api/tasks/'+first['id']).json();assert saved['state']=='completed',saved.get('error')
    detail=client.get(root).json()
    linked=next(r for r in detail['links'] if r['kind']=='conversation')
    assert linked['resource']['kind']==purpose and linked['resource']['state']=='completed'
    inventory=client.get(root+'/question-sources').json()
    source=next(r for r in inventory['items'] if str(r['id'])==first['id'])
    assert source['eligible'] and source['kind']=='conversation'
    # A different project question can actually read the result as earlier analysis.
    another=client.post(root+'/questions',json={**body,'revision':detail['project']['revision'],'request_id':str(uuid4()),'sources':[]}).json()['task']
    value=tools.invoke(raw(another['id']),'lumen_project_source_read',{key:source[key] for key in ('id','kind','revision')},uuid4())
    assert saved['result'] in value['text']
    child=client.post('/api/tasks',json=dict(prompt='Please refine this',parent_id=first['id'],idempotency_key=str(uuid4())))
    assert child.status_code==200,child.text
    assert child.json()['project_context']['purpose']==purpose
    assert project_chat.bound(raw(child.json()['id']))['selected']==selected


def test_reader_cannot_create_result_and_invalid_purpose_has_no_side_effect(isolated_database):
    owner,user,p,note=setup();client,reader=account();root='/api/project-collections/'+p['id']
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(p['id'],reader['id']))
    for purpose in ('analysis','research'):
        request_id=str(uuid4());body=dict(request_id=request_id,revision=p['revision'],question='Research this',project_chat=True,purpose=purpose)
        assert client.post(root+'/questions',json=body).status_code==403
        with connection() as db:assert not db.execute("SELECT 1 FROM tasks WHERE actor_id=%s AND idempotency_key LIKE %s",(reader['id'],'%'+request_id)).fetchone()
        assert owner.post(root+'/questions',json={**body,'project_chat':False}).status_code==422
