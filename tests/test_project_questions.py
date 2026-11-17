from database import DataOwner
from uuid import uuid4

from test_auth import account
from test_project_collections import create
from database import connection


def setup_question():
    client, user = account()
    project = create(client)
    note = client.post('/api/documents', json={'kind':'note','title':'Measured result','body':'The measured value is 37.','ai_allowed':True}).json()
    linked = client.post(f"/api/project-collections/{project['id']}/links", json={'revision':project['revision'],'kind':'note','resource_id':note['id']})
    assert linked.status_code == 200, linked.text
    body = dict(request_id=str(uuid4()), revision=linked.json()['revision'], question='What is the measured value?', sources=[dict(id=note['id'],kind='note',revision=note['revision'])])
    return client, user, linked.json(), note, body


def test_question_uses_explicit_sources_private_output_citations_and_atomic_link(isolated_database):
    client, user, project, note, body = setup_question()
    root=f"/api/project-collections/{project['id']}"
    preview=client.get(root+'/question-sources').json()
    assert preview['items'][0]['eligible']
    assert 'body' not in preview['items'][0]
    response=client.post(root+'/questions',json=body)
    assert response.status_code==200,response.text
    result=response.json(); task=result['task']
    assert result['linked'] and task['can_write'] and 'workspace_id' not in task
    assert task['attachments'][0]['id']==note['id']
    assert f"/?app=note&document={note['id']}" in task['prompt']
    assert client.post(root+'/questions',json=body).json()['task']['id']==task['id']
    changed={**body,'question':'Different question'}
    assert client.post(root+'/questions',json=changed).status_code==409
    with connection(user['id']) as db:
        assert db.execute('SELECT data_owner FROM tasks WHERE id=%s',(task['id'],)).fetchone()['data_owner']==DataOwner(user['id'])
        assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
    assert len(client.get(root).json()['links'])==2


def test_question_rechecks_project_source_revision_and_ai_consent(isolated_database):
    client,user,project,note,body=setup_question();url=f"/api/project-collections/{project['id']}/questions"
    with connection(user['id']) as db: db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(note['id'],))
    assert client.post(url,json=body).status_code==403
    with connection(user['id']) as db: db.execute('UPDATE documents SET ai_allowed=true,revision=revision+1 WHERE id=%s',(note['id'],))
    assert client.post(url,json=body).status_code==409
    stranger,_=account()
    assert stranger.post(url,json=body).status_code==404
    unlinked=client.post('/api/documents',json={'title':'Other source','body':'Not linked','ai_allowed':True}).json()
    body['sources']=[dict(id=unlinked['id'],kind='note',revision=unlinked['revision'])]
    assert client.post(url,json=body).status_code==409
    with connection(user['id']) as db: assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==0


def test_reader_question_does_not_grant_original_access_or_mutate_project(isolated_database):
    client,user,project,note,body=setup_question();reader,person=account()
    with connection() as db: db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    root=f"/api/project-collections/{project['id']}"
    preview=reader.get(root+'/question-sources').json()
    assert preview['items'][0]['title'] is None and not preview['items'][0]['eligible']
    assert reader.post(root+'/questions',json=body).status_code==404
    body['sources']=[]
    response=reader.post(root+'/questions',json=body)
    assert response.status_code==200,response.text
    assert not response.json()['linked']
    assert len(client.get(root).json()['links'])==1
    assert client.get('/api/tasks/'+response.json()['task']['id']).status_code==404
