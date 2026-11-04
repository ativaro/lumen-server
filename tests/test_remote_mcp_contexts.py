"""Explicit private Code/routine grants never export the service credential."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import remote_mcp, native_tools
from server.db import connection
from server.code_native_turns import CodeTask
from server.jobs import submit
from server.data_ownership import DataOwner
from test_remote_mcp import isolated as isolated, setup, save, HEADER, URL
from test_native_tools import running


def code_task(client, user, entry, mode='build'):
    with connection(user['id']) as db:
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                   (entry['id'], user['id'], 'a'*40))
        job = submit(CodeTask(prompt='Use the explicitly delegated service', idempotency_key='code-native:'+entry['id']+':'+uuid4().hex,
                             data_owner=DataOwner(user['id'])), {'id':user['id']}, transaction=db, native_code=True)
        db.execute('SELECT lumen_bind_code_native_turn(%s,%s,%s,%s,NULL,NULL,%s)',
                   (job['id'], entry['id'], mode, 'ses_'+uuid4().hex, client.headers['X-Lumen-CSRF']))
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                          (job['id'],)).fetchone()


def grant(client, saved, area, ids, consent=True):
    return client.put('/api/services/mcp/'+saved['id']+'/'+area,
                      json=dict(revision=saved['revision'], ids=ids, allow_tools=consent))


def test_code_grant_is_exact_build_only_and_uses_secret_free_relay():
    client,user,body=setup(); saved=save(client,body)
    entries=[client.post('/api/code-library',json=dict(kind='code',title=title)).json() for title in ('Selected','Other')]
    task=code_task(client,user,entries[0]); other=code_task(client,user,entries[1]); plan=code_task(client,user,entries[0],'plan')
    from server.assistant_tools import catalogue
    from server.code_native_tools import NAMES, BROWSER_TOOLS
    assert {row['name'] for row in catalogue({**task,'_code_project':True,'_code_mode':'build'})} == NAMES | BROWSER_TOOLS | {'lumen_wait'}
    assert {row['name'] for row in catalogue({**plan,'_code_project':True,'_code_mode':'plan'})} == {'lumen_code_material_read','lumen_code_process_status'}
    assert not remote_mcp.configuration(task)['entries']
    response=grant(client,saved,'code',[entries[0]['id']]);assert response.status_code==200,response.text
    saved=response.json();cfg=remote_mcp.configuration(task)
    assert cfg['entries'] and not remote_mcp.configuration(other)['entries']
    assert not remote_mcp.configuration(plan)['entries']
    assert HEADER not in str(cfg) and URL not in str(cfg) and not cfg['ports']
    assert next(iter(cfg['entries'].values()))['url'].startswith('remote-mcp:')
    assert remote_mcp.configuration(running(client,user))['entries'], 'Personal access remains personal'
    response=grant(client,saved,'code',[],False);assert response.status_code==200,response.text
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg['refs'])


@pytest.mark.parametrize('blocked',['foreign','archived','kind','no_consent','duplicate'])
def test_code_delegation_rejects_wrong_owner_or_implicit_scope(blocked):
    client,_,body=setup();saved=save(client,body);other,_=setup()[:2]
    entry=(other if blocked=='foreign' else client).post('/api/code-library',json=dict(kind='tool' if blocked=='kind' else 'code',title='Selection')).json()
    if blocked=='archived':
        with connection() as db:db.execute('UPDATE code_library SET archived=true WHERE id=%s',(entry['id'],))
    ids=[entry['id']]*(2 if blocked=='duplicate' else 1)
    assert grant(client,saved,'code',ids,blocked!='no_consent').status_code in (400,403,404,409)


def test_routine_needs_separate_background_grant_and_current_revision():
    client,user,body=setup();saved=save(client,body)
    routine=client.post('/api/routines',json=dict(name='Background check',kind='assistant',prompt='Check the service')).json()
    task=running(client,user)
    with connection() as db:
        task=db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,tools_enabled=false WHERE id=%s RETURNING *',
                        (routine['id'],routine['revision'],task['id'])).fetchone()
    assert not native_tools.enabled(task) and not remote_mcp.configuration(task)['entries']
    response=grant(client,saved,'routines',[routine['id']],False);assert response.status_code==400
    response=grant(client,saved,'routines',[routine['id']]);assert response.status_code==200,response.text
    saved=response.json();assert native_tools.enabled(task)
    cfg=remote_mcp.configuration(task);assert cfg['entries'] and HEADER not in str(cfg)
    from server.assistant_tools import catalogue
    assert {row['name'] for row in catalogue(task)}=={'lumen_wait'}
    with connection() as db:db.execute('UPDATE routines SET revision=revision+1 WHERE id=%s',(routine['id'],))
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg['refs'])


def test_stored_code_mcp_crosses_real_native_relay_without_exporting_or_accepting_credentials(monkeypatch):
    monkeypatch.setattr('server.code_native_tools.runtime',lambda *args,**kwargs:dict(names=[],fingerprint='unused'))
    import httpx
    from test_vault_mcp_transport import Harness
    client,user,body=setup();saved=save(client,body)
    entry=client.post('/api/code-library',json=dict(kind='code',title='Bound code')).json()
    task=code_task(client,user,entry)
    response=grant(client,saved,'code',[entry['id']]);assert response.status_code==200,response.text
    saved=response.json();h=Harness(monkeypatch)
    with native_tools.binding({**task,'_code_project':True,'_code_mode':'build'},lambda:None) as native:
        remote=next(iter(native['remote_mcp'].values()))
        assert HEADER not in str(native['remote_mcp']) and URL not in str(native['remote_mcp'])
        assert remote['url'].startswith('http://127.0.0.1:') and not native['remote_ports']
        assert httpx.post(remote['url'],json={}).status_code==401
        headers={**remote['headers'],'Content-Type':'application/json','Cookie':'never-forward=this'}
        response=httpx.post(remote['url'],headers=headers,json=dict(jsonrpc='2.0',id=1,method='tools/list'))
        assert response.status_code==200,response.text
        assert h.calls[-1].headers['authorization']==HEADER and 'cookie' not in h.calls[-1].headers
        assert h.calls[-1].headers['host']=='remote.test'
        count=len(h.calls)
        response=grant(client,saved,'code',[],False);assert response.status_code==200
        response=httpx.post(remote['url'],headers=headers,json=dict(jsonrpc='2.0',id=2,method='tools/list'))
        assert response.status_code==409 and len(h.calls)==count


@pytest.mark.parametrize('loss',['archive','account_disabled'])
def test_code_rechecks_current_entry_and_account_authority(loss):
    client,user,body=setup();saved=save(client,body)
    entry=client.post('/api/code-library',json=dict(kind='code',title='Bound code')).json();task=code_task(client,user,entry)
    response=grant(client,saved,'code',[entry['id']]);assert response.status_code==200
    cfg=remote_mcp.configuration(task)
    if loss=='archive':
        with connection() as db:db.execute('UPDATE code_library SET archived=true WHERE id=%s',(entry['id'],))
    else:
        with connection() as db:db.execute('UPDATE users SET active=false WHERE id=%s',(user['id'],))
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg['refs'])


@pytest.mark.parametrize('area',['code','routines'])
def test_vault_context_selection_survives_renewal_and_expired_background_grant_stops(monkeypatch,vault_storage,area):
    from test_vault_catalogue import setup as vault_setup
    from test_vault_mcp import propose, approve
    from server import vault_mcp
    import httpx
    from urllib.parse import urlsplit
    client,user,_,entry=vault_setup(monkeypatch)
    monkeypatch.setattr(httpx,'head',lambda url,headers,**kwargs:client.head(urlsplit(url).path,headers=headers))
    proposal=propose(client,user,entry);approve(client,proposal).raise_for_status()
    saved=client.get('/api/services/mcp').json()[0]
    if area=='code':
        selected=client.post('/api/code-library',json=dict(kind='code',title='Vault project')).json()
        task=code_task(client,user,selected)
    else:
        selected=client.post('/api/routines',json=dict(name='Vault background',kind='assistant',prompt='Check')).json()
        task=running(client,user)
        with connection() as db:
            task=db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,tools_enabled=false WHERE id=%s RETURNING *',
                            (selected['id'],selected['revision'],task['id'])).fetchone()
    response=grant(client,saved,area,[selected['id']]);assert response.status_code==200,response.text
    assert response.json()['grant_expires'] is None
    renewed=client.post('/api/services/mcp/'+saved['id']+'/renew',json={});renewed.raise_for_status()
    approve(client,renewed.json()).raise_for_status()
    saved=client.get('/api/services/mcp').json()[0]
    assert saved['code_ids' if area=='code' else 'routine_ids']==[selected['id']]
    cfg=remote_mcp.configuration(task);assert cfg['entries']
    token=vault_mcp.ticket(task,cfg['refs'][0])
    assert client.head('/api/internal/vault-mcp/'+saved['id'],headers={'Authorization':'Bearer '+token}).status_code==204
    vault_mcp._grants[saved['id']]['deadline']=0
    with pytest.raises(HTTPException):remote_mcp.check(task,cfg['refs'])
    if area=='routines':
        assert native_tools.enabled(task), 'An expired Vault grant must not silently select a different engine route'
        with pytest.raises(HTTPException):remote_mcp.configuration(task)


def test_routine_worker_uses_native_tools_and_preserves_selected_source_and_findings(monkeypatch,tmp_path):
    import json
    from psycopg.types.json import Jsonb
    from server import worker
    from server.findings import instruction
    from test_native_tools import rpc
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,body=setup();saved=save(client,body)
    note=client.post('/api/documents',json=dict(title='Selected source',body='private-source-marker',ai_allowed=True)).json()
    routine=client.post('/api/routines',json=dict(name='Review service',kind='assistant',prompt='Check the selected service',source_ids=[note['id']])).json()
    task=client.post('/api/tasks',json=dict(prompt=routine['prompt'],idempotency_key=uuid4().hex)).json()
    with connection() as db:
        db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true,tools_enabled=false,context_ids=%s WHERE id=%s',
                   (routine['id'],routine['revision'],Jsonb([note['id']]),task['id']))
    assert grant(client,saved,'routines',[routine['id']]).status_code==200
    observed=[]
    def answer(bound,context,check,progress):
        assert 'private-source-marker' in context
        native=bound['_native'];assert native['remote_mcp'] and HEADER not in str(native['remote_mcp'])
        names={row['name'] for row in rpc(native,'tools/list').json()['result']['tools']}
        assert names=={'lumen_wait'}
        check();observed.append(True)
        return json.dumps(dict(summary='Synthetic routine completed',findings=[]))
    monkeypatch.setattr('server.engine.respond',answer)
    monkeypatch.setattr(worker,'respond',lambda *args:pytest.fail('MCP routine used the old decision path'))
    worker.execute(task['id'])
    with connection() as db:
        result=db.execute('SELECT state,result,error FROM tasks WHERE id=%s',(task['id'],)).fetchone()
    assert observed and result['state']=='completed',result
    assert result['result']=='Synthetic routine completed'
    assert 'No external tools or changes are allowed' in instruction()
    assert 'No external tools or changes are allowed' not in instruction(delegated_services=True)
