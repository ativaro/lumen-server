from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection

pytestmark = pytest.mark.usefixtures('isolated_database')


def make(client, kind='tool', **extra):
    body={'kind':kind, 'title':'Monatsbericht', 'definition':{'prompt':'Erstelle einen Bericht'}, **extra}
    if kind=='app':
        # Legacy fixtures exercise existing app data through its retained import path.
        response=client.post('/api/code-library/import',json={'format':'lumen-tool/1','kind':kind,'title':body['title'],
                            'description':body.get('description',''),'definition':body['definition']})
        if response.status_code==200 and 'project_id' in body:
            item=response.json()
            response=client.put('/api/code-library/'+item['id'],json={**{k:item[k] for k in ('kind','title','description','definition','revision')},'project_id':body['project_id']})
    else:response = client.post('/api/code-library', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_private_catalog_revisions_filters_templates():
    a, user = account(); b, _ = account()
    entry = make(a, definition={'prompt':'Erstelle einen Bericht', 'source_task':''})
    url = '/api/code-library/'+entry['id']
    assert b.get(url).status_code == 404
    assert b.get('/api/code-library').json()['items'] == []
    edited = a.put(url, json={**{k:entry[k] for k in ('kind','title','description','definition','project_id','revision')}, 'favorite':True})
    assert edited.status_code == 200, edited.text
    assert a.put(url, json={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')}).status_code == 409
    assert len(a.get('/api/code-library?favorite=true&query=MONAT&kind=tool').json()['items']) == 1
    assert a.get('/api/code-library?query=%25').json()['items'] == []
    template = a.get(url+'/template').json()
    assert template['definition'] == {'prompt':'Erstelle einen Bericht'}
    imported = b.post('/api/code-library/import', json=template).json()
    assert imported['id'] != entry['id'] and not imported['archived'] and not imported['favorite']
    assert imported['project_id'] is None
    template['definition']['directory'] = '/private'
    assert b.post('/api/code-library/import', json=template).status_code == 422
    assert make(a)['id'] != entry['id']
    for text in (' ', '\x00'):
        assert a.post('/api/code-library', json={'kind':'app','title':text,'definition':{}}).status_code == 422
    assert a.post('/api/code-library', json={'kind':'tool','title':'T','definition':{'html':'unsafe'}}).status_code == 422
    assert a.post('/api/code-library', json={'kind':'tool','title':'T','definition':{'directory':'/etc'}}).status_code == 422
    assert a.post('/api/code-library', json={'kind':'tool','title':'T','project_id':str(uuid4())}).status_code == 404
    with connection(b.get('/api/me').json()['user']['id']) as db:
        assert not db.execute('SELECT * FROM code_library WHERE id=%s',(entry['id'],)).fetchall()


def test_real_task_idempotency_new_inputs_and_adoption():
    a, user = account(); b, _ = account(); entry = make(a, 'app')
    url = '/api/code-library/'+entry['id']
    request = {'input':'Mit Tagesvergleich', 'idempotency_key':uuid4().hex}
    first = a.post(url+'/runs', json=request)
    assert first.status_code == 200, first.text
    task = first.json(); assert task['state'] == 'queued' and 'Mit Tagesvergleich' in task['prompt']
    assert 'workspace_id' not in task
    assert a.post(url+'/runs', json=request).json()['id'] == task['id']
    assert a.post(url+'/runs', json={**request,'input':'Andere Eingabe'}).status_code == 409
    assert a.post(url+'/runs', json={'idempotency_key':uuid4().hex,'service_ids':[str(uuid4())]}).status_code in (403,404)
    assert b.post(url+'/runs', json=request).status_code == 404
    assert a.post(url+'/app-result', json={'revision':1}).status_code == 409
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", ('<!doctype html><html><button>Vergleich</button></html>',task['id']))
    adopted = a.post(url+'/app-result', json={'revision':1})
    assert adopted.status_code == 200, adopted.text
    entry = adopted.json()
    preview_url = a.get(url+'/preview').json()['url']
    response = a.get(preview_url)
    assert response.status_code == 200
    assert response.headers['x-frame-options'] == 'SAMEORIGIN'
    assert 'sandbox allow-scripts allow-forms' in response.headers['content-security-policy']
    assert b.get(preview_url).status_code == 404
    preview = response.text
    assert 'sandbox="allow-scripts allow-forms"' in preview and 'allow-same-origin' not in preview and 'frame-src about:' in preview
    saved = a.post('/api/code-library/from-task/'+task['id'], json={})
    assert saved.status_code == 200 and saved.json()['definition']['source_task'] == task['id']
    assert b.post('/api/code-library/from-task/'+task['id'], json={}).status_code == 404
    second = a.post(url+'/runs', json={'idempotency_key':uuid4().hex}).json()
    assert second['id'] != task['id']
    edited = a.put(url,json={**{k:entry[k] for k in ('kind','title','description','definition','project_id','revision')}, 'archived':True})
    assert edited.status_code == 409
    assert a.get('/api/tasks/'+second['id']).json()['state']=='queued'
    assert a.post('/api/tasks/'+second['id']+'/cancel').status_code==200
    edited = a.put(url,json={**{k:entry[k] for k in ('kind','title','description','definition','project_id','revision')}, 'archived':True})
    assert edited.status_code == 200
    assert a.post(url+'/runs', json=request).status_code == 409
    assert a.get(url+'/preview').status_code == 409


def test_archive_pauses_only_own_routine_restore_stays_paused():
    a, _ = account(); b, _ = account()
    routine = a.post('/api/routines', json={'name':'Daily','kind':'assistant','prompt':'Bericht'}).json()
    other = b.post('/api/routines', json={'name':'Other','kind':'assistant','prompt':'Bericht'}).json()
    assert a.post('/api/code-library',json={'kind':'automation','title':'Other','definition':{'routine_id':other['id']}}).status_code == 404
    entry = make(a,'automation',definition={'routine_id':routine['id']})
    assert a.patch('/api/routines/'+routine['id'],json={'enabled':True,'revision':routine['revision']}).status_code == 200
    url = '/api/code-library/'+entry['id']
    for archived in (True,False):
        entry=a.put(url,json={**{k:entry[k] for k in ('kind','title','description','definition','project_id','revision')},'archived':archived}).json()
        assert not a.get('/api/routines').json()[0]['enabled']
    run=a.post(url+'/runs',json={'idempotency_key':uuid4().hex})
    assert run.status_code == 200, run.text
    assert run.json()['prompt']=='Bericht'
    assert run.json()['routine_id'] == routine['id'] and not run.json()['tools_enabled']
    with connection() as db: db.execute('UPDATE routines SET revision=revision+1 WHERE id=%s',(routine['id'],))
    assert a.post(url+'/runs',json={'idempotency_key':run.json()['idempotency_key'].rsplit(':',1)[1]}).status_code==409


def test_pagination_and_lost_bindings_preserve_entries():
    client, user = account()
    with connection(user['id']) as db:
        db.execute("INSERT INTO code_library(owner_id,kind,title,definition) SELECT %s,'tool','Tool '||n,'{}' FROM generate_series(1,103) n", (user['id'],))
    first = client.get('/api/code-library?sort=name').json()
    second = client.get('/api/code-library?sort=name&offset='+str(first['next'])).json()
    assert len(first['items'])==100 and len(second['items'])==3 and second['next'] is None
    assert len({row['id'] for row in first['items']+second['items']})==103
    r = client.post('/api/routines',json={'name':'Remove me','kind':'assistant','prompt':'Prüfe'}).json()
    entry = make(client,'automation',definition={'routine_id':r['id']})
    assert client.delete('/api/routines/'+r['id']).status_code==200
    result = client.put('/api/code-library/'+entry['id'],json={**{key:entry[key] for key in ('kind','title','description','definition','project_id','revision')},'archived':True})
    assert result.status_code==200, result.text
    with connection() as db: db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
    with connection(user['id']) as db: assert not db.execute('SELECT * FROM code_library').fetchall()
