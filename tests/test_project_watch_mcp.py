import json
import os
from uuid import uuid4

import httpx
import pytest

from fastapi import HTTPException
from server import project_watch_mcp as watch, service_access as broker
from server.db import connection
from server.worker import execute
from test_remote_mcp import setup, save, isolated as isolated
from test_projects import collection, save as save_project
from test_project_watch import controlled_watch_model, due
from test_vault_mcp_transport import Harness


def fixture(monkeypatch,service_name="Fixture"):
    client,user,body=setup();body['title']=service_name;saved=save(client,body)
    project=collection(client)['id']
    root=client.get('/api/projects/'+project).json()['project']
    root=save_project(client,project,root,goal='Abweichungen vom freigegebenen Sollwert melden.').json()
    response=client.put('/api/services/mcp/'+saved['id']+'/projects',json=dict(revision=saved['revision'],project_ids=[project],allow_tools=True))
    response.raise_for_status();saved=response.json()
    h=Harness(monkeypatch);calls=[];state={'value':'normal'}
    def handler(request):
        value=json.loads(request.content);method=value['method'];reply=dict(jsonrpc='2.0',id=value.get('id'))
        if method=='initialize':reply['result']=dict(protocolVersion=value['params']['protocolVersion'],capabilities=dict(tools={}),serverInfo=dict(name='Random fixture',version='1'))
        elif method=='notifications/initialized':return httpx.Response(202)
        elif method=='tools/list':reply['result']=dict(tools=[dict(name=name,description='Fixture',inputSchema=dict(type='object',properties={},additionalProperties=False),annotations=dict(readOnlyHint=read,destructiveHint=not read)) for name,read in [('inspect_'+saved['id'][:8],True),('write_'+saved['id'][:8],False)]])
        elif method=='tools/call':
            calls.append(value['params']['name']);reply['result']=dict(content=[dict(type='text',text=json.dumps(state))],isError=False)
        else:reply['result']={}
        if service_name=='Lieferübersicht':
            return h.response(chunks=[b'event: message\ndata: '+json.dumps(reply).encode()+b'\n\n'],media='text/event-stream')
        return h.response(reply)
    h.handler=handler
    post=httpx.post
    def internal(url,**kwargs):
        if url.endswith('/api/internal/project-watch-mcp'):
            assert kwargs['headers']['Origin']==os.environ['LUMEN_ORIGIN']
            return client.post('/api/internal/project-watch-mcp',headers=kwargs['headers'])
        return post(url,**kwargs)
    monkeypatch.setattr(httpx,'post',internal)
    return client,user,saved,project,root,h,state,calls


@pytest.mark.parametrize('service_name', ['Sensorstatus', 'Lieferübersicht'])
def test_selected_mcp_read_changes_and_revocation(monkeypatch, service_name):
    client,user,saved,project,root,h,state,calls=fixture(monkeypatch,service_name)
    tools=client.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools")
    assert tools.status_code==200,tools.text
    assert len(tools.json())==1 and tools.json()[0]['name'].startswith('inspect_')
    selector=dict(kind='mcp',connection_id=saved['id'],tool=tools.json()[0]['name'],arguments={})
    observed=watch.read(user,project,watch.MCPSource.model_validate(selector),saved['revision'])
    assert json.loads(observed['text']) == {'value':'normal'}
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector],quiet_start=0,quiet_end=0))
    assert response.status_code==200,response.text
    routine=response.json()
    monkeypatch.setattr('server.worker.respond',controlled_watch_model(lambda *a:json.dumps(dict(summary='Nichts zu tun',findings=[])), attention='Der aktuelle Zustand weicht vom Sollwert ab.'))
    task=due(routine)[0];execute(task['id']);assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert len(due(routine))==1
    state['value']='abweichend'
    def answer(task,context,check,progress):
        check();source=next(s for s in json.loads(context)['sources'] if s['kind']=='mcp')
        return json.dumps(dict(summary='Abweichung',findings=[dict(key=source['anchor_id']+':status',title='Abweichung',detail='Sollwert prüfen.',next_step='Quelle ansehen.',evidence=[dict(kind='mcp',id=source['id'],revision=source['revision'],quote='abweichend')])]))
    monkeypatch.setattr('server.worker.respond',controlled_watch_model(answer, attention='Der aktuelle Zustand weicht vom Sollwert ab.'))
    task=due(routine)[0];execute(task['id']);assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert client.get('/api/projects/'+project+'/suggestions').json()[0]['evidence'][0]['kind']=='mcp'
    client.delete('/api/services/'+saved['id']).raise_for_status()
    before=len(calls);due(routine)
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']
    assert len(calls)==before and all(name.startswith('inspect_') for name in calls)


def test_mcp_writer_foreign_target_and_invalid_ticket_never_called(monkeypatch):
    client,user,saved,project,root,h,state,calls=fixture(monkeypatch)
    selector=dict(kind='mcp',connection_id=saved['id'],tool='write_'+saved['id'][:8],arguments={})
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector]))
    assert response.status_code==403,response.text
    assert not calls
    other,_,_=setup()
    assert other.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools").status_code==404
    assert client.post('/api/internal/project-watch-mcp',headers={'Authorization':'Bearer invalid'}).status_code==403


def test_expired_vault_grant_never_contacts_mcp(monkeypatch):
    client,user,saved,project,root,h,state,calls=fixture(monkeypatch)
    with connection() as db:
        row=db.execute('SELECT * FROM service_access WHERE id=%s',(saved['id'],)).fetchone()
        cfg=broker.config(row);cfg['vault_ref']={'entry_id':str(uuid4())}
        db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',
                   (broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(),saved['id']))
    def expired(*args):raise HTTPException(409,'Expired fixture')
    monkeypatch.setattr(watch.vault_mcp,'live',expired)
    assert client.get(f"/api/projects/{project}/watch/mcp/{saved['id']}/tools").status_code==409
    assert not h.calls and not calls


def test_revoke_while_model_runs_blocks_publication(monkeypatch):
    client,user,saved,project,root,h,state,calls=fixture(monkeypatch)
    selector=dict(kind='mcp',connection_id=saved['id'],tool='inspect_'+saved['id'][:8],arguments={})
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=[selector],quiet_start=0,quiet_end=0));response.raise_for_status()
    def answer(task,context,check,progress):
        assert 'normal' in context
        client.delete('/api/services/'+saved['id']).raise_for_status()
        check()
        raise AssertionError('Revoked source remained accessible')
    monkeypatch.setattr('server.worker.respond',answer)
    task=due(response.json())[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]


def test_cancelled_stream_releases_relay_resources():
    import asyncio
    from types import SimpleNamespace
    closed=[]
    class Stream:
        async def aclose(self):raise RuntimeError('stream closing failed')
    class Resources:
        async def close(self):closed.append(True)
    async def run():
        with pytest.raises(RuntimeError):
            await watch.RelayStream(SimpleNamespace(body_iterator=Stream(),resources=Resources())).aclose()
    asyncio.run(run())
    assert closed==[True]
