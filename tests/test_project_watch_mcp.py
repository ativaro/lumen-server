"""Project observations use the actual native TLS transport and worker gateway."""
from rust_tool_fixture import native_routines as native_routines
import json
from uuid import uuid4

import pytest
from server import project_watch_mcp as watch, service_access as broker
from server.db import connection
from server.task_execution import execute
from test_auth import account
from test_projects import save as save_project
from test_project_watch import controlled_watch_model, due
from test_rust_api import rust_server as rust_server, auth
from test_rust_mcp_watch import peer as peer, configured
from rust_tool_fixture import drive_tools as drive_tools

@pytest.fixture(autouse=True)
def isolated_case(isolated_database, drive_tools):
    yield


def fixture(monkeypatch, peer, rust_server, service_name="Fixture"):
    client, user, project, saved = configured(peer)
    project = project['id']
    root = client.get('/api/projects/'+project).json()['project']
    root = save_project(client,project,root,goal='Abweichungen vom freigegebenen Sollwert melden.').json()
    peer['watch'] = {'value': 'normal'}
    peer['watch_tool'] = 'inspect_'+saved['id'][:8]
    peer['watch_calls'] = []
    peer['sse'] = service_name == 'Lieferübersicht'
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL', str(rust_server.base_url).rstrip('/'))
    return client, user, saved, project, root, peer, peer['watch'], peer['watch_calls']


@pytest.mark.parametrize('service_name', ['Sensorstatus', 'Lieferübersicht'])
def test_selected_mcp_read_changes_and_revocation(monkeypatch, peer, rust_server, service_name):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server,service_name)
    tools=rust_server.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools", headers=auth(client))
    assert tools.status_code==200,tools.text
    assert len(tools.json())==1 and tools.json()[0]['name'].startswith('inspect_')
    selector=dict(kind='mcp',connection_id=saved['id'],tool=tools.json()[0]['name'],arguments={})
    observed=watch.read(user,project,watch.MCPSource.model_validate(selector),saved['revision'])
    assert json.loads(observed['text']) == {'value':'normal'}
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector],quiet_start=0,quiet_end=0))
    assert response.status_code==200,response.text
    routine=response.json()
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(lambda *a:json.dumps(dict(summary='Nichts zu tun',findings=[])), attention='Der aktuelle Zustand weicht vom Sollwert ab.'))
    task=due(routine)[0]
    execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert len(due(routine))==1
    state['value']='abweichend'
    def answer(task,context,check,progress):
        check()
        source=next(s for s in json.loads(context)['sources'] if s['kind']=='mcp')
        return json.dumps(dict(summary='Abweichung',findings=[dict(key=source['anchor_id']+':status',title='Abweichung',detail='Sollwert prüfen.',next_step='Quelle ansehen.',evidence=[dict(kind='mcp',id=source['id'],revision=source['revision'],quote='abweichend')])]))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(answer, attention='Der aktuelle Zustand weicht vom Sollwert ab.'))
    task=due(routine)[0]
    execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    path='/api/projects/'+project+'/suggestions'
    expected=client.get(path).json()
    assert expected[0]['evidence'][0]['kind']=='mcp'
    before=len(calls)
    native=rust_server.get(path,headers=auth(client))
    assert native.status_code==200,native.text
    assert native.json()==expected
    assert len(calls)==before

    client.delete('/api/services/'+saved['id']).raise_for_status()
    assert rust_server.get(path,headers=auth(client)).json()==[]
    before=len(calls)
    due(routine)
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']
    assert len(calls)==before and all(name.startswith('inspect_') for name in calls)


def test_mcp_writer_foreign_target_and_invalid_ticket_never_called(monkeypatch, peer, rust_server):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server)
    selector=dict(kind='mcp',connection_id=saved['id'],tool='write_state',arguments={})
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector]))
    assert response.status_code==403,response.text
    assert not calls
    other,_=account()
    assert rust_server.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools", headers=auth(other)).status_code==404
    assert rust_server.post('/api/internal/project-watch-mcp',headers={'Authorization':'Bearer invalid'}).status_code==403


def test_missing_vault_grant_never_contacts_mcp(monkeypatch, peer, rust_server):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server)
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM service_access WHERE id=%s',(saved['id'],)).fetchone()
        cfg=broker.config(row)
        cfg['vault_ref']={'entry_id':str(uuid4())}
        db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',
                   (broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(),saved['id']))
    before=len(peer['methods'])
    assert rust_server.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools", headers=auth(client)).status_code==409
    assert len(peer['methods'])==before and not calls


def test_revoke_while_model_runs_blocks_publication(monkeypatch, peer, rust_server):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server)
    selector=dict(kind='mcp',connection_id=saved['id'],tool=peer['watch_tool'],arguments={})
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector],quiet_start=0,quiet_end=0))
    response.raise_for_status()
    def answer(task,context,check,progress):
        assert 'normal' in context
        client.delete('/api/services/'+saved['id']).raise_for_status()
        check()
        raise AssertionError('Revoked source remained accessible')
    monkeypatch.setattr('server.task_execution.respond',answer)
    task=due(response.json())[0]
    execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]


def test_activation_releases_database_during_remote_read_and_rechecks_revocation(monkeypatch,peer,rust_server):
    import time
    from concurrent.futures import ThreadPoolExecutor
    client,_,saved,project,root,_,_,_=fixture(monkeypatch,peer,rust_server)
    selector=dict(kind='mcp',connection_id=saved['id'],tool=peer['watch_tool'],arguments={})
    peer['block_call']=True
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(rust_server.put,'/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector]))
        assert peer['call_ready'].wait(3)
        started=time.monotonic()
        try:
            client.delete('/api/services/'+saved['id']).raise_for_status()
            assert time.monotonic()-started < 1
        finally:
            peer['call_release'].set()
        result=pending.result(timeout=5)
    assert result.status_code in (403,404,409),result.text
    assert client.get('/api/projects/'+project+'/watch').json()['routine'] is None
