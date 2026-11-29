"""Project observations use the actual native TLS transport and worker gateway."""
from rust_tool_fixture import native_routines as native_routines
import json
from uuid import uuid4

import pytest
from database import connection
from native_worker import execute
from test_auth import account
from test_projects import save as save_project
from test_project_watch import controlled_watch_model, due
from test_rust_api import rust_server as rust_server, auth
from test_rust_mcp_watch import peer as peer, configured
from rust_tool_fixture import drive_tools as drive_tools
from accounts import no_quiet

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




def test_mcp_writer_foreign_target_and_invalid_ticket_never_called(monkeypatch, peer, rust_server):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server)
    selector=dict(kind='mcp',connection_id=saved['id'],tool='write_state',arguments={})
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector]))
    assert response.status_code==403,response.text
    assert not calls
    other,_=account()
    assert rust_server.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools", headers=auth(other)).status_code==404
    assert rust_server.post('/api/internal/project-watch-mcp',headers={'Authorization':'Bearer invalid'}).status_code==403




def test_revoke_while_model_runs_blocks_publication(monkeypatch, peer, rust_server):
    client,user,saved,project,root,_,state,calls=fixture(monkeypatch,peer,rust_server)
    selector=dict(kind='mcp',connection_id=saved['id'],tool=peer['watch_tool'],arguments={})
    no_quiet(client)
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(client),json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector]))
    response.raise_for_status()
    def answer(task,context,check,progress):
        assert 'normal' in context
        client.delete('/api/services/'+saved['id']).raise_for_status()
        check()
        raise AssertionError('Revoked source remained accessible')
    monkeypatch.setattr('native_worker.respond',answer)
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
