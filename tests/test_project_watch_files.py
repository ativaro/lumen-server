from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
import pytest

from server.worker import execute
from test_auth import account
from test_project_watch import controlled_watch_model, setup_watch, due


def upload(client, body, previous=None):
    response = client.post('/api/files', files={'file': (previous['name'] if previous else 'terms.txt', body, 'text/plain')},
                           data={} if previous is None else {'replaces':previous['id'], 'expected_revision':previous['revision']})
    assert response.status_code == 200, response.text
    return response.json()


def configure(client, project, root, routine, file):
    return client.put(f'/api/projects/{project}/watch',json=dict(
        revision=routine['revision'],project_revision=root['revision'],enabled=True,
        source_ids=[file['id']],quiet_start=0,quiet_end=0))


def test_file_versions_compare_contents_skip_rename_and_stop_on_trash(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,root,note,routine=setup_watch()
    original=upload(client,b'Fee: 10 CHF.\n')
    response=configure(client,project,root,routine,original)
    assert response.status_code==200,response.text
    routine=response.json()
    monkeypatch.setattr('server.worker.respond',controlled_watch_model(lambda task,context,*args: json.dumps({'summary':context,'findings':[]}), attention='Der Preis hat sich erhöht.'))
    first=due(routine)[0];execute(first['id'])
    assert client.get('/api/tasks/'+str(first['id'])).json()['state']=='completed'
    renamed=client.patch('/api/files/'+original['id'],json=dict(name='renamed.txt',folder_id=None,revision=original['revision'],trashed=False)).json()
    assert len(due(routine))==1
    changed=upload(client,b'Fee: 25 CHF.\n',renamed)

    def answer(task,context,check,progress):
        check()
        assert 'Fee: 10 CHF.' in context and 'Fee: 25 CHF.' in context
        return json.dumps(dict(summary='Price changed',findings=[dict(
            key=original['id']+':fee',title='Preis erhöht',detail='10 auf 25 CHF.',next_step='Preis prüfen.',
            evidence=[dict(kind='file',id=original['id'],revision=original['version'],quote='Fee: 10 CHF.'),
                      dict(kind='file',id=changed['id'],revision=changed['version'],quote='Fee: 25 CHF.')])]))
    monkeypatch.setattr('server.worker.respond',controlled_watch_model(answer, attention='Der Preis hat sich erhöht.'))
    second=due(routine)[0];execute(second['id'])
    assert client.get('/api/tasks/'+str(second['id'])).json()['state']=='completed'
    finding=client.get(f'/api/projects/{project}/suggestions').json()[0]
    assert {e['id'] for e in finding['evidence']}=={original['id'],changed['id']}
    assert client.get('/api/files/'+original['id']+'/content').content==b'Fee: 10 CHF.\n'
    assert client.get('/api/files/'+changed['id']+'/content').content==b'Fee: 25 CHF.\n'
    client.patch('/api/files/'+changed['id'],json=dict(name=changed['name'],folder_id=None,revision=changed['revision'],trashed=True)).raise_for_status()
    assert not client.get(f'/api/projects/{project}/suggestions').json()
    due(routine)
    assert not client.get(f'/api/projects/{project}/watch').json()['routine']['enabled']


def test_watch_rejects_another_users_file(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,root,note,routine=setup_watch()
    stranger,_=account();foreign=upload(stranger,b'Private terms.\n')
    assert configure(client,project,root,routine,foreign).status_code==409


def test_partial_file_cannot_publish_a_full_comparison(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,root,note,routine=setup_watch()
    original=upload(client,b'Long document.\n')
    response=configure(client,project,root,routine,original)
    assert response.status_code==200,response.text
    monkeypatch.setattr('server.context.read',lambda *a,**k:dict(title='Long',text='Only a part',next_offset=100))
    called=[]
    monkeypatch.setattr('server.worker.respond',lambda *a:called.append(True))
    task=due(response.json())[0];execute(task['id'])
    assert not called
    result=client.get('/api/tasks/'+str(task['id'])).json()
    assert result['state']=='failed' and 'Lesebudget' in result['error']
    assert client.get(f'/api/projects/{project}/suggestions').json()==[]


def test_selecting_later_version_keeps_family_identity(isolated_database, monkeypatch, tmp_path):
    from server.db import connection
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,root,note,routine=setup_watch()
    first=upload(client,b'First version.\n')
    current=upload(client,b'Second version.\n',first)
    response=configure(client,project,root,routine,current)
    assert response.status_code==200,response.text
    assert response.json()['source_ids']==[first['family']]
    collection=client.get('/api/project-collections/'+project).json()['project']
    client.post('/api/project-collections/'+project+'/links',json=dict(
        revision=collection['revision'],kind='file',resource_id=current['id'])).raise_for_status()
    assert client.get('/api/projects/'+project).json()['files'][0]['anchor_id']==first['family']
    with connection(user['id']) as db:
        db.execute('''INSERT INTO documents(id,data_owner,author_id,kind,title,body,ai_override)
            SELECT %s,data_owner,author_id,kind,title,body,true FROM documents WHERE id=%s''',
            (first['family'],note['id']))
    root=client.get('/api/projects/'+project).json()['project']
    rejected=configure(client,project,root,response.json(),current)
    assert rejected.status_code==409 and 'eindeutig' in rejected.json()['detail']


@pytest.mark.parametrize('change', ['trash', 'version'])
def test_file_changed_during_evaluation_cannot_publish(isolated_database, monkeypatch, tmp_path, change):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,root,note,routine=setup_watch()
    original=upload(client,b'Fee: 10 CHF.\n')
    response=configure(client,project,root,routine,original)
    assert response.status_code==200,response.text
    routine=response.json()

    def answer(task,context,check,progress):
        assert 'Fee: 10 CHF.' in context
        if change=='trash':
            client.patch('/api/files/'+original['id'],json=dict(name=original['name'],folder_id=None,
                revision=original['revision'],trashed=True)).raise_for_status()
        else:
            upload(client,b'Fee: 25 CHF.\n',original)
        check()
        pytest.fail('Stale or withdrawn file allowed publication')

    monkeypatch.setattr('server.worker.respond',answer)
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get(f'/api/projects/{project}/suggestions').json()==[]
