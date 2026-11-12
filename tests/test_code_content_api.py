import json
from datetime import date,timedelta
from uuid import uuid4
import pytest

from test_auth import account
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def project_tasks(client):
    pid=str(uuid4())
    response=client.post('/api/project-collections',json=dict(id=pid,title='Renovierung Küche'))
    assert response.status_code==200,response.text
    parent=str(uuid4())
    assert client.post(f'/api/projects/{pid}/items',json=dict(id=parent,parent_id=pid,kind='initiative',title='Küche')).status_code==200
    tasks=[]
    for title,due in [('Budget abstimmen',date.today()+timedelta(days=3)),('Fronten wählen',date.today()+timedelta(days=20))]:
        response=client.post(f'/api/projects/{pid}/items',json=dict(id=str(uuid4()),parent_id=parent,kind='manual',title=title))
        assert response.status_code==200,response.text
        item=response.json()
        response=client.put(f"/api/projects/{pid}/items/{item['id']}",json={**item,'due':due.isoformat(),'notes':'Konkreter Aufgabentext '+title})
        assert response.status_code==200,response.text
        tasks.append(response.json())
    return pid,tasks


def entry(client,blocks):
    nodes=[dict(id=uuid4().hex,kind='manual',title='Start',config=json.dumps(dict(kind='text',blocks=blocks))),
           dict(id=uuid4().hex,kind='notify',title='Projektüberblick',config='')]
    response=client.post('/api/code-library',json=dict(kind='automation',title='Inhalte prüfen',definition={'flow':json.dumps(dict(version=3,nodes=nodes))}))
    assert response.status_code==200,response.text
    return response.json()


def start(client,item,testing=True):
    response=client.post(f"/api/code-library/{item['id']}/block-runs",json=dict(revision=item['revision'],testing=testing,idempotency_key=uuid4().hex))
    assert response.status_code==200,response.text
    return response.json()


def advance(client,item,run):
    response=client.post(f"/api/code-library/{item['id']}/block-runs/{run['id']}",json=dict(revision=run['revision'],action='next'))
    assert response.status_code==200,response.text
    return response.json()


def test_real_content_catalog_preview_and_run_receive_the_same_due_tasks():
    client,user=account();pid,tasks=project_tasks(client)
    blocks=[dict(kind='tasks',project_id=pid,scope='due',ids=[])]
    response=client.get('/api/code-library/content/catalog',params=dict(kind='tasks',project_id=pid))
    assert response.status_code==200,response.text
    assert {x['id'] for x in response.json()['items']}=={x['id'] for x in tasks}
    response=client.post('/api/code-library/content/preview',json=dict(blocks=blocks))
    assert response.status_code==200,response.text
    assert [x['title'] for x in response.json()['groups'][0]['items']]==['Budget abstimmen']
    item=entry(client,blocks);run=advance(client,item,start(client,item))
    assert 'Konkreter Aufgabentext Budget abstimmen' in run['value']['text']
    assert 'Fronten wählen' not in run['value']['text']
    assert advance(client,item,run)['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM notifications WHERE title='Projektüberblick'").fetchone()['n']==0


def test_foreign_projects_and_selected_tasks_never_expand_scope():
    client,_=account();other,_=account();pid,tasks=project_tasks(client)
    blocks=[dict(kind='tasks',project_id=pid,scope='selected',ids=[tasks[0]['id']])]
    assert other.post('/api/code-library/content/preview',json=dict(blocks=blocks)).status_code==404
    other_pid,other_tasks=project_tasks(other)
    blocks[0]['ids']=[other_tasks[0]['id']]
    response=client.post('/api/code-library/content/preview',json=dict(blocks=blocks))
    assert response.status_code==403 and response.json()['detail']=='Eine ausgewählte Aufgabe ist nicht mehr freigegeben oder gehört nicht zum Projekt.',response.text
    assert other_tasks[0]['title'] not in response.text


def test_catalog_keeps_task_texts_source_eligibility_and_paging():
    client,_=account()
    pid,tasks=project_tasks(client)
    response=client.get('/api/code-library/content/catalog',params=dict(kind='tasks',project_id=pid,offset=1))
    assert response.status_code==200,response.text
    page=response.json()
    assert page['next_offset'] is None and len(page['items'])==1
    assert {'notes','goal','due','state','updated','revision','project_id'}<=set(page['items'][0])
    assert page['items'][0]['notes'].startswith('Konkreter Aufgabentext ')
    blocked=client.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Gesperrt',body='privat',ai_allowed=False)).json()
    open_note=client.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Offen',body='frei',ai_allowed=True)).json()
    response=client.get('/api/code-library/content/catalog',params=dict(kind='sources'))
    assert response.status_code==200,response.text
    eligible={x['id']:x['eligible'] for x in response.json()['items']}
    assert eligible[blocked['id']] is False and eligible[open_note['id']] is True
    response=client.get('/api/code-library/content/catalog',params=dict(kind='inbox_tasks',project_id=pid))
    assert response.status_code==422 and response.json()['detail']=='Persönliche Aufgaben haben kein Quellprojekt.'
    for params in (dict(kind='unknown'),dict(kind='tasks',offset=5001),dict(kind='tasks',project_id='x')):
        assert client.get('/api/code-library/content/catalog',params=params).status_code==422,params
    with connection() as db:
        db.execute('UPDATE project_collections SET archived=true WHERE id=%s',(pid,))
    response=client.get('/api/code-library/content/catalog',params=dict(kind='tasks',project_id=pid))
    assert response.status_code==409 and response.json()['detail']=='Das Quellprojekt ist archiviert.'


def test_test_runs_do_not_consume_changes_and_successful_real_runs_do():
    client,user=account();pid,tasks=project_tasks(client)
    blocks=[dict(kind='changes',project_id=pid,scope='new')]
    item=entry(client,blocks)
    for testing in [True,False]:
        run=start(client,item,testing)
        assert len(run['value']['contents']['groups'][0]['items'])==2
        run=advance(client,item,run);assert advance(client,item,run)['state']=='completed'
    response=client.post('/api/code-library/content/preview',json=dict(blocks=blocks,entry_id=item['id'],revision=item['revision']))
    assert response.status_code==200,response.text
    assert response.json()['since'] is not None
    assert response.json()['groups'][0]['items']==[]
    review=client.post('/api/code-library/'+item['id']+'/block-preview',json=dict(revision=item['revision']))
    assert review.status_code==200,review.text
    assert 'Budget abstimmen' not in review.json()['labels'][0]
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM notifications WHERE title='Projektüberblick'").fetchone()['n']==1


def test_source_opt_out_after_start_blocks_further_effects():
    client,user=account()
    response=client.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Wünsche und Maße',body='Ausgewählter Inhalt',ai_allowed=True))
    assert response.status_code==200,response.text
    note=response.json();blocks=[dict(kind='sources',scope='selected',refs=[dict(kind='note',id=note['id'])])]
    item=entry(client,blocks);run=advance(client,item,start(client,item,False))
    assert 'Ausgewählter Inhalt' in run['value']['text']
    with connection(user['id']) as db:db.execute('UPDATE documents SET ai_allowed=false,revision=revision+1 WHERE id=%s',(note['id'],))
    failed=advance(client,item,run)
    assert failed['state']=='failed'
    with connection(user['id']) as db:assert db.execute("SELECT count(*) AS n FROM notifications WHERE title='Projektüberblick'").fetchone()['n']==0


def test_file_selection_follows_its_family_and_fences_a_later_replacement():
    client,user=account()
    first=client.post('/api/files',files={'file':('source.txt',b'First version','text/plain')}).json()
    blocks=[dict(kind='sources',scope='selected',refs=[dict(kind='file',id=first['id'])])]
    second=client.post('/api/files',data={'replaces':first['id']},files={'file':('source.txt',b'Second version','text/plain')}).json()
    item=entry(client,blocks);run=advance(client,item,start(client,item,False))
    assert 'Second version' in run['value']['text']
    assert run['value']['contents']['refs'][0]['id']==second['id']
    replacement=client.post('/api/files',data={'replaces':second['id']},files={'file':('source.txt',b'Third version','text/plain')})
    assert replacement.status_code==200,replacement.text
    assert advance(client,item,run)['state']=='failed'
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM notifications WHERE title='Projektüberblick'").fetchone()


def test_completed_conversation_and_task_run_are_new_even_if_created_before_baseline():
    from test_projects import collection,create,save
    client,user=account();project=collection(client)
    parent=create(client,project['id'],project['id'],'Plan')
    task=create(client,project['id'],parent['id'],'Analyze','analysis')
    task=save(client,project['id'],task,goal='Check synthetic project basis').json()
    response=client.post('/api/projects/'+project['id']+'/items/'+task['id']+'/runs',json=dict(revision=task['revision'],request_id=str(uuid4())))
    assert response.status_code==200,response.text
    work=response.json()
    blocks=[dict(kind='changes',project_id=project['id'],scope='new')]
    item=entry(client,blocks);run=advance(client,item,start(client,item,False));assert advance(client,item,run)['state']=='completed'
    # No project item edit or project.changed event is involved in completion.
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result='Synthetic completion',updated=clock_timestamp() WHERE id=%s",(work['id'],))
    response=client.post('/api/code-library/content/preview',json=dict(blocks=blocks,entry_id=item['id'],revision=item['revision']))
    assert response.status_code==200,response.text
    assert any(x['id']==task['id'] and x['state']=='completed' for x in response.json()['groups'][0]['items'])
    conversation=work['id']
    with connection(user['id']) as db:db.execute("UPDATE tasks SET conversation_id=%s WHERE id=%s",(conversation,work['id']))
    blocks=[dict(kind='conversations',scope='new',ids=[conversation])]
    item=entry(client,blocks);run=advance(client,item,start(client,item,False));assert advance(client,item,run)['state']=='completed'
    with connection(user['id']) as db:db.execute("UPDATE tasks SET result='New completed contribution',updated=clock_timestamp(),context_revision=context_revision+1 WHERE id=%s",(work['id'],))
    preview=client.post('/api/code-library/content/preview',json=dict(blocks=blocks,entry_id=item['id'],revision=item['revision']))
    assert preview.status_code==200 and len(preview.json()['groups'][0]['items'])==1,preview.text


def test_own_project_write_refreshes_its_guard_and_can_notify():
    client,user=account();pid,tasks=project_tasks(client)
    blocks=[dict(kind='tasks',project_id=pid,scope='selected',ids=[tasks[0]['id']])]
    item=entry(client,blocks)
    from test_code_management import payload
    flow=json.loads(item['definition']['flow']);flow['nodes'].insert(1,dict(id=uuid4().hex,kind='project_note',title='Ergebnis übernehmen',config=json.dumps(dict(project_id=pid,revision=client.get('/api/project-collections/'+pid).json()['project']['revision']))))
    response=client.put('/api/code-library/'+item['id'],json=payload(item,definition={'flow':json.dumps(flow)}))
    assert response.status_code==200,response.text
    item=response.json();run=start(client,item,False)
    for _ in range(3):run=advance(client,item,run)
    assert run['state']=='completed',run
    with connection(user['id']) as db:assert db.execute("SELECT 1 FROM notifications WHERE title='Projektüberblick'").fetchone()


def test_personal_task_contents_cannot_be_written_into_an_unrelated_shared_project():
    from test_code_management import payload
    client,user=account();_,reader=account()
    source,tasks=project_tasks(client);target,target_tasks=project_tasks(client)
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(target,reader['id']))
    item=entry(client,[dict(kind='tasks',scope='selected',ids=[tasks[0]['id']])])
    flow=json.loads(item['definition']['flow']);flow['nodes'][1]=dict(id=uuid4().hex,kind='create_task',title='Private source must stay private',config=json.dumps(dict(project_id=target,parent_id=target_tasks[0]['parent_id'])))
    response=client.put('/api/code-library/'+item['id'],json=payload(item,definition={'flow':json.dumps(flow)}))
    assert response.status_code==200,response.text
    item=response.json();run=advance(client,item,start(client,item,False));run=advance(client,item,run)
    assert run['state']=='failed',run
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM project_items WHERE title='Private source must stay private'").fetchone()
