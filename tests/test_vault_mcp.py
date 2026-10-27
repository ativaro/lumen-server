"""Vault references, explicit session delegation and normal task authority."""
import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_vault_catalogue import setup, ORIGIN, SECRET
from test_native_tools import running
from test_auth import account
from server import assistant_tools, remote_mcp, vault_catalogue
from server.db import connection

pytestmark = pytest.mark.usefixtures('vault_storage')

@pytest.fixture(autouse=True)
def isolation(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path/'key'))
    monkeypatch.setattr(vault_catalogue.service_access,'resolve',lambda parsed:'192.168.120.30')

def propose(client, user, entry, connection_id=None):
    from server import vault_mcp
    return vault_mcp.propose(user, uuid4(), entry['id'], 'Lumen synthetic MCP', '/mcp', 'Connect the saved service', connection_id)

def approve(client, proposal):
    return client.post(f"/api/vault/assistant/requests/{proposal['id']}/approve",json=dict(origin=ORIGIN,url=ORIGIN+'/mcp',token_secret=SECRET))

def test_propose_does_not_connect_and_one_consent_saves_only_a_reference(monkeypatch):
    from server import vault_mcp
    client,user,_,entry=setup(monkeypatch)
    proposal=propose(client,user,entry)
    assert proposal['state']=='pending' and client.get('/api/services/mcp').json()==[]
    assert SECRET not in json.dumps(proposal,default=str)
    result=approve(client,proposal)
    assert result.status_code==200 and result.json()['state']=='completed',result.text
    rows=client.get('/api/services/mcp').json()
    assert len(rows)==1 and rows[0]['credential_source']=='vault' and rows[0]['grant_expires']
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM service_access WHERE id=%s',(rows[0]['id'],)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    assert cfg['vault_ref']['entry_id']==entry['id']
    assert SECRET not in json.dumps(cfg) and '/mcp' not in cfg.get('url','') and not cfg.get('headers')
    assert approve(client,proposal).status_code==409
    assert vault_mcp.live(row,cfg)['token_secret']==SECRET

@pytest.mark.parametrize('change',[{'origin':'https://other.example'},{'url':'https://other.example/mcp'},
    {'url':ORIGIN+'/mcp#fragment'},{'url':'http://vault-fixture.example/mcp'},
    {'token_secret':'secret\r\nInjected: yes'},{'password':SECRET}])
def test_bad_envelopes_fail_without_echo_or_persist(monkeypatch,change):
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry)
    value=dict(origin=ORIGIN,url=ORIGIN+'/mcp',token_secret=SECRET);value.update(change)
    response=client.post(f"/api/vault/assistant/requests/{p['id']}/approve",json=value)
    assert response.status_code in (400,409,422) and SECRET not in response.text
    assert client.get('/api/services/mcp').json()==[]

def test_renew_reuses_connection_with_version_cas_and_explicit_revoke(monkeypatch):
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    identity=str(p['action']['connection_id'])
    client.delete(f'/api/services/mcp/{identity}/grant').raise_for_status()
    row=client.get('/api/services/mcp').json()[0];assert row['grant_expires'] is None
    renewed=client.post(f'/api/services/mcp/{identity}/renew',json={}).json()
    assert str(renewed['id'])!=str(p['id']) and str(renewed['action']['connection_id'])==identity
    approved=approve(client,renewed);assert approved.status_code==200,approved.text
    rows=client.get('/api/services/mcp').json();assert len(rows)==1 and rows[0]['revision']==3
    assert client.post('/api/services/mcp',json=dict(id=identity,revision=3,title='edit',allow_tools=True)).status_code==409
    stranger,_=account()
    assert stranger.delete(f'/api/services/mcp/{identity}/grant').status_code==404
    assert stranger.post(f'/api/services/mcp/{identity}/renew',json={}).status_code==404

def test_logout_and_vault_hide_revoke_ram_grant(monkeypatch):
    from server import vault_mcp
    client,user,body,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    with connection(user['id']) as db:row=db.execute('SELECT * FROM service_access WHERE id=%s',(p['action']['connection_id'],)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    client.put('/api/vault/assistant/catalogue',json={**body,'entries':[]}).raise_for_status()
    with pytest.raises(HTTPException):vault_mcp.live(row,cfg)
    client.put('/api/vault/assistant/catalogue',json=body).raise_for_status()
    # Restoring the labels does not resurrect the revoked in-memory lease.
    with pytest.raises(HTTPException):vault_mcp.live(row,cfg)
    p=propose(client,user,entry,row['id']);approve(client,p).raise_for_status()
    with connection(user['id']) as db:row=db.execute('SELECT * FROM service_access WHERE id=%s',(row['id'],)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    client.post('/api/auth/logout',json={}).raise_for_status()
    with pytest.raises(HTTPException):vault_mcp.live(row,cfg)

def test_connector_ticket_is_task_bound_not_a_credential_or_general_proxy(monkeypatch):
    from server import vault_mcp
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    task=running(client,user)
    with connection(user['id']) as db:row=db.execute('SELECT * FROM service_access WHERE id=%s',(p['action']['connection_id'],)).fetchone()
    ticket=vault_mcp.ticket(task,dict(id=str(row['id']),revision=row['revision'],origin=row['origin']))
    assert SECRET not in ticket
    assert client.head(f"/api/internal/vault-mcp/{row['id']}",headers={'Authorization':'Bearer '+ticket}).status_code==204
    assert client.head(f"/api/internal/vault-mcp/{uuid4()}",headers={'Authorization':'Bearer '+ticket}).status_code==403
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    assert client.head(f"/api/internal/vault-mcp/{row['id']}",headers={'Authorization':'Bearer '+ticket}).status_code in (403,409)


def test_project_delegation_requires_fresh_vault_approval_and_survives_renewal(monkeypatch):
    from server import vault_mcp
    from test_project_collections import create
    from test_remote_mcp import project_task

    client,user,_,entry=setup(monkeypatch)
    proposal=propose(client,user,entry)
    approve(client,proposal).raise_for_status()
    identity=proposal['action']['connection_id']
    selected,other=create(client,'Selected'),create(client,'Other')
    row=client.get('/api/services/mcp').json()[0]
    changed=client.put(f'/api/services/mcp/{identity}/projects',json=dict(revision=row['revision'],project_ids=[selected['id']],allow_tools=True))
    assert changed.status_code==200,changed.text
    assert changed.json()['grant_expires'] is None
    renewed=client.post(f'/api/services/mcp/{identity}/renew',json={}).json()
    approve(client,renewed).raise_for_status()
    saved=client.get('/api/services/mcp').json()[0]
    assert saved['project_ids']==[selected['id']] and saved['grant_expires']
    for project,expected in [(selected,204),(other,403)]:
        task=project_task(client,project)
        ticket=vault_mcp.ticket(task,dict(id=str(identity),revision=saved['revision']))
        assert client.head(f'/api/internal/vault-mcp/{identity}',headers={'Authorization':'Bearer '+ticket}).status_code==expected

def test_task_tools_expose_proposal_and_status_but_no_secret_or_approval(monkeypatch):
    client,user,_,entry=setup(monkeypatch);task=running(client,user)
    names={r['name'] for r in assistant_tools.catalogue(task)}
    assert {'lumen_vault_mcp_propose','lumen_vault_mcp_status'}<=names
    assert not any('approve' in n for n in names)
    result=assistant_tools.invoke(task,'lumen_vault_mcp_propose',dict(entry_id=entry['id'],title='Lumen service',path='/mcp',reason='Use service'),uuid4())
    assert result['state']=='pending' and SECRET not in json.dumps(result)


def test_expiry_prunes_without_access_and_old_failure_cannot_delete_new_grant(monkeypatch):
    from server import vault_mcp
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    identity=str(p['action']['connection_id'])
    with connection(user['id']) as db:row=db.execute('SELECT * FROM service_access WHERE id=%s',(identity,)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    original=vault_mcp._grants[identity]
    replacement={**original,'nonce':str(uuid4())}
    def withdrawn(db,scope,lock=False):
        with vault_mcp._lock:vault_mcp._grants[identity]=replacement
        raise HTTPException(409,'Synthetic concurrent renewal')
    monkeypatch.setattr(vault_mcp.vault,'current_version',withdrawn)
    with pytest.raises(HTTPException):vault_mcp.live(row,cfg)
    assert vault_mcp._grants[identity] is replacement
    replacement['deadline']=0
    vault_mcp.prune()
    assert identity not in vault_mcp._grants


@pytest.mark.parametrize('change', ['expiry', 'revoke', 'renewal'])
def test_grant_ending_during_authority_check_never_returns_old_credentials(monkeypatch, change):
    from server import vault_mcp
    client,user,_,entry=setup(monkeypatch)
    proposal=propose(client,user,entry);approve(client,proposal).raise_for_status()
    identity=str(proposal['action']['connection_id'])
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM service_access WHERE id=%s',(identity,)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    grant=vault_mcp._grants[identity]
    replacement={**grant,'nonce':str(uuid4()),'revision':grant['revision']+1}
    original=vault_mcp.broker.origin

    def end_grant(*args, **kwargs):
        result=original(*args, **kwargs)
        with vault_mcp._lock:
            if change=='expiry':grant['deadline']=0
            elif change=='revoke':vault_mcp.discard(identity)
            else:vault_mcp._grants[identity]=replacement
        return result

    monkeypatch.setattr(vault_mcp.broker,'origin',end_grant)
    with pytest.raises(HTTPException,match='Sitzungsfreigabe'):
        vault_mcp.live(row,cfg)
    assert vault_mcp._grants.get(identity) is (replacement if change=='renewal' else None)


def test_mobile_consent_does_not_override_opted_out_services(monkeypatch):
    from test_vault_remote_unlock import mobile
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry)
    phone=mobile(user)
    identity=phone.get('/api/me').json()['user']['device_id']
    path='/api/devices/'+identity+'/data-access'
    rights=client.get(path).json()
    client.put(path,json=dict(areas=[a for a in rights['areas'] if a!='services'],revision=rights['revision'])).raise_for_status()
    approved=approve(phone,p)
    assert approved.status_code==200,approved.text
    profile=phone.get('/api/me').json()['user']
    assert 'services' not in profile['capabilities']
    assert phone.get('/api/services/mcp').status_code==403
    task=running(client,user)
    with connection() as db:
        task=db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *',
                        (profile['device_id'],task['id'])).fetchone()
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:remote_mcp.authority(db,task)


def test_mobile_uses_browser_approved_vault_mcp_with_current_services_grant(monkeypatch):
    from server import assistant_tools
    import httpx
    from urllib.parse import urlsplit
    from test_vault_remote_unlock import mobile
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry)
    approve(client,p).raise_for_status()
    phone=mobile(user)
    assert 'services' in phone.get('/api/me').json()['user']['capabilities']
    # Route the worker HEAD through the real in-process API and its ticket/session guards.
    monkeypatch.setattr(httpx, 'head', lambda url, **kwargs: client.head(urlsplit(url).path, headers=kwargs['headers']))
    task=running(phone,user)
    config=remote_mcp.configuration(task)
    assert len(config['entries'])==1
    assert next(iter(config['entries'].values()))['url'].startswith('vault-mcp:')
    assert SECRET not in str(config)
    names={x['name'] for x in assistant_tools.catalogue(task)}
    assert {'lumen_vault_mcp_propose','lumen_vault_mcp_status'}<=names
    remote_mcp.check(task,config['refs'])
    client.delete('/api/services/mcp/'+str(p['action']['connection_id'])+'/grant').raise_for_status()
    with pytest.raises(HTTPException):remote_mcp.check(task,config['refs'])


def test_desktop_approver_keeps_exact_vault_session_revision(monkeypatch):
    from server import vault_mcp
    from test_desktop_app_session import paired
    from test_desktop_vault import connect, BLOB
    owner,user,device,native=paired();client=connect(owner,user,device,native)
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS',ORIGIN)
    version=str(uuid4());client.post('/api/vault/personal/versions/'+version,content=BLOB).raise_for_status()
    entry=dict(id=str(uuid4()),title='Lumen synthetic MCP',kind='token',origin=ORIGIN)
    client.put('/api/vault/assistant/catalogue',json=dict(scope='personal',version_id=version,entries=[entry])).raise_for_status()
    p=propose(client,user,entry);approved=approve(client,p);assert approved.status_code==200,approved.text
    with connection(user['id']) as db:row=db.execute('SELECT * FROM service_access WHERE id=%s',(p['action']['connection_id'],)).fetchone()
    cfg=vault_catalogue.service_access.config(row)
    assert vault_mcp.live(row,cfg)['token_secret']==SECRET
    grant=vault_mcp._grants[str(row['id'])]
    lease=(grant['nonce'],grant['deadline'],grant['expires'])
    renewal=native.post('/bridge/apps/session-renew',json=dict(app='vault',session_hash=grant['session_hash']))
    renewal.raise_for_status()
    assert vault_mcp.live(row,cfg) is grant
    assert (grant['nonce'],grant['deadline'],grant['expires'])==lease
    with connection() as db:db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s',(device['id'],))
    with pytest.raises(HTTPException):vault_mcp.live(row,cfg)


def test_expiry_forgets_upstream_sessions_and_old_revoke_keeps_newer_lease(monkeypatch):
    from server import vault_mcp, vault_mcp_transport as transport
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    identity=str(p['action']['connection_id']);grant=vault_mcp._grants[identity]
    scope=(grant['nonce'],'synthetic-task')
    handle=transport._handle(scope,'synthetic-upstream-session')
    assert transport._session(scope,handle)=='synthetic-upstream-session'
    vault_mcp.discard(identity,through_revision=grant['revision']-1)
    assert identity in vault_mcp._grants
    grant['deadline']=0;vault_mcp.prune()
    with pytest.raises(transport._Reject):transport._session(scope,handle)


def test_finished_tasks_release_session_capacity_without_revoking_the_grant(monkeypatch):
    from server import vault_mcp, vault_mcp_transport as transport
    client,user,_,entry=setup(monkeypatch);p=propose(client,user,entry);approve(client,p).raise_for_status()
    identity=str(p['action']['connection_id']);grant=vault_mcp._grants[identity]
    previous=running(client,user)
    key=lambda task:str(task['id'])+':'+str(task['generation'])
    old=transport._handle((grant['nonce'],key(previous)),'upstream-previous')
    # Only one upstream session is allowed here; the next live task must reclaim it.
    monkeypatch.setattr(transport,'SESSIONS_PER_GRANT',1)
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(previous['id'],))
    task=running(client,user)
    ref=dict(id=identity,revision=grant['revision'],origin=ORIGIN)
    token=vault_mcp.ticket(task,ref)
    assert client.head('/api/internal/vault-mcp/'+identity,headers={'Authorization':'Bearer '+token}).status_code==204
    with pytest.raises(transport._Reject):transport._session((grant['nonce'],key(previous)),old)
    new=transport._handle((grant['nonce'],key(task)),'upstream-current')
    assert transport._session((grant['nonce'],key(task)),new)=='upstream-current'
    assert vault_mcp._grants[identity]['nonce']==grant['nonce']
