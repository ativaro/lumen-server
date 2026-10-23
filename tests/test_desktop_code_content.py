from uuid import uuid4
import pytest
from server.db import connection
from test_auth import account
from test_desktop_code_delegation import environment
from test_code_content_api import project_tasks,entry,start,advance

pytestmark=pytest.mark.usefixtures('isolated_database')


def test_shared_code_window_uses_same_task_content_with_its_device_grants():
    owner,user,device,native,code,actor=environment(('code','tasks','projects','notifications'))
    pid,tasks=project_tasks(owner)
    response=code.get('/api/code-library/content/catalog',params=dict(kind='projects'))
    assert response.status_code==200,response.text
    assert any(p['id']==pid for p in response.json()['items'])
    blocks=[dict(kind='tasks',project_id=pid,scope='selected',ids=[tasks[0]['id']])]
    response=code.post('/api/code-library/content/preview',json=dict(blocks=blocks))
    assert response.status_code==200,response.text
    assert response.json()['groups'][0]['items'][0]['id']==tasks[0]['id']
    item=entry(code,blocks);run=advance(code,item,start(code,item,False))
    assert 'Konkreter Aufgabentext Budget abstimmen' in run['value']['text']
    assert advance(code,item,run)['state']=='completed'


def test_missing_source_permission_hides_names_and_denies_guessed_note():
    owner,user,device,native,code,actor=environment()
    note=owner.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Nicht freigegebener Name',body='privat',ai_allowed=True)).json()
    response=code.get('/api/code-library/content/catalog',params=dict(kind='sources'))
    assert response.status_code==200,response.text
    assert note['id'] not in str(response.json()) and note['title'] not in response.text
    response=code.post('/api/code-library/content/preview',json=dict(blocks=[dict(kind='sources',scope='selected',refs=[dict(kind='note',id=note['id'])])]))
    assert response.status_code==403 and note['title'] not in response.text,response.text


def test_missing_project_grant_denies_content_catalog_and_preview():
    owner,user,device,native,code,actor=environment()
    pid,tasks=project_tasks(owner)
    response=code.get('/api/code-library/content/catalog',params=dict(kind='tasks',project_id=pid))
    assert response.status_code==403,response.text
    response=code.post('/api/code-library/content/preview',json=dict(blocks=[dict(kind='tasks',project_id=pid,scope='open')]))
    assert response.status_code==403,response.text


@pytest.mark.parametrize('late_source',[False,True])
def test_cached_runs_and_idempotent_replay_do_not_borrow_original_source_grants(late_source):
    owner,user,device,native,code,actor=environment()
    note=owner.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Private source title',body='PRIVATE-CACHED-TEXT',ai_allowed=True)).json()
    item=entry(owner,[dict(kind='text',text='Read selected source')] if late_source else [dict(kind='sources',scope='selected',refs=[dict(kind='note',id=note['id'])])])
    if late_source:
        import json
        from test_code_management import payload
        flow=json.loads(item['definition']['flow']);flow['nodes'].insert(1,dict(id=uuid4().hex,kind='read_file',title='Read selected source',config=json.dumps(dict(kind='note',id=note['id'],revision=note['revision'],mode='reference'))))
        response=owner.put('/api/code-library/'+item['id'],json=payload(item,definition={'flow':json.dumps(flow)}))
        assert response.status_code==200,response.text
        item=response.json()
    run=start(owner,item)
    for _ in range(3 if late_source else 2):run=advance(owner,item,run)
    assert run['state']=='completed'
    listed=code.get('/api/code-library/'+item['id']+'/block-runs')
    assert listed.status_code==200,listed.text
    assert listed.json()[0]['value']['redacted']
    assert note['title'] not in listed.text and 'PRIVATE-CACHED-TEXT' not in listed.text
    replay=code.post('/api/code-library/'+item['id']+'/block-runs',json=dict(revision=item['revision'],testing=True,idempotency_key=run['idempotency_key']))
    assert replay.status_code==200 and replay.json()['value']['redacted'],replay.text
    terminal=code.post('/api/code-library/'+item['id']+'/block-runs/'+run['id'],json=dict(revision=run['revision'],action='next'))
    assert terminal.status_code==200 and terminal.json()['value']['redacted'],terminal.text
    assert not owner.get('/api/code-library/'+item['id']+'/block-runs').json()[0]['value'].get('redacted')


def test_denied_candidates_do_not_hide_the_next_source_page_or_consume_changes():
    owner,user,device,native,code,actor=environment(('code','tasks','projects','artifacts','drive'))
    file=owner.post('/api/files',files={'file':('Visible source.txt',b'visible','text/plain')}).json()
    for n in range(51):
        assert owner.post('/api/documents',json=dict(operation_id=str(uuid4()),title='Hidden '+str(n),body='private',ai_allowed=True)).status_code==200
    response=code.get('/api/code-library/content/catalog',params=dict(kind='sources'))
    assert response.status_code==200,response.text
    assert response.json()==dict(items=[],next_offset=50)
    response=code.get('/api/code-library/content/catalog',params=dict(kind='sources',offset=50))
    assert response.status_code==200,response.text
    assert [x['id'] for x in response.json()['items']]==[file['id']]
    response=code.post('/api/code-library/content/preview',json=dict(blocks=[dict(kind='changes',scope='new')]))
    assert response.status_code==413,response.text
