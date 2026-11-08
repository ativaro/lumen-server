"""Project source selectors use native readers under the project and source grants."""
import pytest
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_api import rust_server as rust_server, auth
from test_projects import collection
from test_auth import account


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def test_project_source_options_match_existing_reads(imap_server,rust_server,monkeypatch,tmp_path):
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    path=f'/api/projects/{project}/watch/source-options'
    for kind in ('accounts','calendars','tasks','services','folders'):
        query={'kind':kind,'account_id':cfg['id']}
        expected=owner.get(path,params=query)
        actual=rust_server.get(path,headers=auth(owner),params=query)
        assert actual.status_code==expected.status_code==200,(kind,actual.text)
        assert actual.json()==expected.json(),kind
    foreign,_=account()
    assert rust_server.get(path,headers=auth(foreign),params={'kind':'accounts'}).status_code==404
    assert rust_server.get(path,headers=auth(owner),params={'kind':'folders'}).status_code==422


def test_native_mail_capture_matches_the_observed_content(imap_server,rust_server,monkeypatch,tmp_path):
    import json
    from server import service_access,project_watch_external
    import hashlib
    from test_rust_mail_body import mixed
    mixed(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    selection={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    message=owner.get('/api/inbox/accounts/'+cfg['id']+'/messages/1',params={'validity':7}).json()
    body=json.dumps({key:message[key] for key in ('subject','sender','sent','body')},ensure_ascii=False,sort_keys=True)
    digest=hashlib.sha256(body.encode()).hexdigest()
    revision=int(digest[:12],16)+1
    anchor=project_watch_external.identity(project_watch_external.MailFolder(**selection))
    snapshot={'id':anchor,'account_revision':1,'entries':[{'id':message['reference_id'],'uid':1,'validity':'7','sha256':digest,'revision':revision}]}
    sources=[{'id':message['reference_id'],'kind':'inbox','anchor_id':anchor,'title':message['subject'],'revision':revision,'body':body}]
    def capture(**changes):
        value={'purpose':'project-watch-mail','user_id':str(user['id']),'project_id':project,'selection':selection,'refresh':True,'content':True,**changes}
        ticket=service_access.service_cipher().encrypt(json.dumps(value).encode()).decode()
        return rust_server.post('/api/internal/project-watch-mail',headers={'Authorization':'Bearer '+ticket})
    actual=capture()
    assert actual.status_code==200,actual.text
    got_body=actual.json()['sources'][0]['body']
    want_body=sources[0]['body']
    assert got_body==want_body
    assert actual.json()=={'snapshot':snapshot,'sources':sources}
    assert capture(expected=snapshot,refresh=False,content=False).json()=={'snapshot':snapshot,'sources':[]}
    changed={**snapshot,'account_revision':snapshot['account_revision']+1}
    assert capture(expected=changed).status_code==409
    assert capture(purpose='other').status_code==403
    assert rust_server.post('/api/internal/project-watch-mail',headers={'Authorization':'Bearer invalid'}).status_code==403


def test_native_mail_activation_uses_live_sources_and_permissions(imap_server,rust_server,monkeypatch,tmp_path):
    from test_projects import save
    from test_rust_mail_body import mixed
    from uuid import uuid4
    from server.db import connection
    mixed(imap_server)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    root=owner.get('/api/projects/'+project).json()['project']
    root=save(owner,project,root,goal='Änderungen im Postfach erkennen.').json()
    selection={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    body={'revision':0,'project_revision':root['revision'],'enabled':True,'source_ids':[selection],'quiet_start':0,'quiet_end':0}
    path='/api/projects/'+project+'/watch'
    response=rust_server.put(path,headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    assert response.json()['enabled'] and response.json()['source_ids']==[selection]
    assert set(imap_server['parts_read'])=={'1','2'}
    identity=str(uuid4())
    personal={'revision':0,'title':'Persönliche Post','prompt':'Wichtige Änderungen erkennen.','enabled':True,'source_ids':[selection],'quiet_start':0,'quiet_end':0}
    reply=rust_server.put('/api/observations/'+identity,headers=auth(owner),json=personal)
    assert reply.status_code==200,reply.text
    owner.delete('/api/inbox/accounts/'+cfg['id']).raise_for_status()
    before=imap_server['logins']
    personal['revision']=reply.json()['revision']
    rejected=rust_server.put('/api/observations/'+identity,headers=auth(owner),json=personal)
    assert rejected.status_code==404,rejected.text
    assert imap_server['logins']==before
    with connection() as db:
        assert db.execute('SELECT revision FROM routines WHERE id=%s',(identity,)).fetchone()['revision']==personal['revision']


@pytest.mark.parametrize('personal',[False,True])
def test_native_mail_proposal_reads_sources_before_review(imap_server,rust_server,monkeypatch,tmp_path,personal):
    from test_projects import save
    from test_rust_mail_body import mixed,leaf
    from rust_tool_fixture import running
    from server import assistant_tools
    from server.db import connection
    from uuid import uuid4
    mixed(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    selected={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    config={'revision':0,'enabled':True,'prompt':'Notice important mail changes.','source_ids':[selected],'quiet_start':0,'quiet_end':0}
    task=running(owner,user)
    if personal:
        config['title']='Mail watch'
        name='lumen_observation_propose';args={'configuration':config}
    else:
        project=collection(owner)['id']
        root=owner.get('/api/projects/'+project).json()['project']
        root=save(owner,project,root,goal='Notice changes in selected mail.').json()
        config['project_revision']=root['revision']
        name='lumen_project_watch_propose';args={'project_id':project,'configuration':config}
    call=uuid4()
    result=assistant_tools.execute(task,name,args,call,lambda:None)
    assert result.get('active') is False,result
    assert result['snapshot']['external'][0]['entries']
    path='/api/observations/proposals/'+str(call) if personal else '/api/projects/'+project+'/watch/proposals/'+str(call)
    reviewed=rust_server.get(path,headers=auth(owner))
    assert reviewed.status_code==200,reviewed.text
    assert reviewed.json()['snapshot']==result['snapshot']
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM routines WHERE user_id=%s',(user['id'],)).fetchone()['n']==0
    imap_server['body_parts']={'1':b'The selected message changed.'}
    imap_server['bodystructure']=leaf('text/plain',imap_server['body_parts']['1'])
    assert rust_server.get(path,headers=auth(owner)).status_code==409


def test_snapshot_detects_changed_content_without_flag_noise(imap_server,rust_server,monkeypatch,tmp_path):
    import json
    from server import service_access
    from test_rust_mail_body import mixed,leaf
    mixed(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    selection={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    def read(**changes):
        ticket={'purpose':'project-watch-mail','user_id':str(user['id']),'project_id':project,'selection':selection,'refresh':True,'content':True,**changes}
        encoded=service_access.service_cipher().encrypt(json.dumps(ticket).encode()).decode()
        return rust_server.post('/api/internal/project-watch-mail',headers={'Authorization':'Bearer '+encoded})
    first=read();assert first.status_code==200,first.text
    initial=first.json()['snapshot']
    assert read(expected=initial,refresh=False).json()['snapshot']==initial
    imap_server['body_parts']={'1':b'A different deadline.'}
    imap_server['bodystructure']=leaf('text/plain',imap_server['body_parts']['1'])
    assert read(expected=initial,refresh=False).status_code==409
    updated=read();assert updated.status_code==200,updated.text
    assert updated.json()['snapshot']!=initial
    assert updated.json()['sources'][0]['id']==first.json()['sources'][0]['id']


@pytest.mark.parametrize("change",["body","revoke","truncated"])
def test_code_child_retains_actual_mail_source_authority(imap_server,rust_server,monkeypatch,tmp_path,change):
    import json
    from uuid import uuid4
    from server import service_access
    from server.db import connection
    from test_rust_mail_body import mixed,leaf
    from test_code_block_v3 import node,plan
    from test_code_runtime_v3 import entry,start,advance
    mixed(imap_server)
    if change=="truncated":
        raw=b"x"*600000
        imap_server["body_parts"]={"1":raw}
        imap_server["bodystructure"]=leaf("text/plain",raw)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    # HEAD validates the task ticket without executing a remote tool.
    origin='https://192.0.2.71'
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS',origin)
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')",(origin,user['id']))
    reply=owner.post('/api/services/mcp',json={'id':str(uuid4()),'revision':0,'title':'Synthetic task service','url':origin+'/mcp','headers':{},'allow_tools':True})
    assert reply.status_code==200,reply.text
    service=reply.json()
    source={'kind':'message','trigger':{'kind':'message','account_id':cfg['id'],'mailbox':'INBOX','sample':{'uid':1,'validity':'7'}}}
    item=entry(owner,plan(source,node('agent','Read the selected input.')))
    url,run,_=start(owner,item,False)
    run=advance(owner,url,run)
    run=advance(owner,url,run)
    identity=run['value']['steps'][1]['task_id']
    if change=="truncated":
        assert run['state']=='failed' and identity is None
        assert 'zu groß' in run['value']['steps'][1]['error']
        return
    with connection(user['id']) as db:
        task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(identity,)).fetchone()
        from server.remote_mcp import authority
        authority(db,task)
    ticket=service_access.service_cipher().encrypt(json.dumps({'purpose':'remote-mcp','user_id':str(user['id']),'task_id':identity,'generation':1,'connection_id':service['id'],'revision':service['revision']}).encode()).decode()
    headers={'Authorization':'Bearer '+ticket}
    path='/api/internal/remote-mcp/'+service['id']
    reply=rust_server.head(path,headers=headers)
    assert reply.status_code==204,reply.status_code
    if change=="revoke":
        owner.delete("/api/inbox/accounts/"+cfg["id"]).raise_for_status()
        assert rust_server.head(path,headers=headers).status_code in (403,404,409)
        return
    imap_server['body_parts']={'1':b'Changed input after the Code child started.'}
    imap_server['bodystructure']=leaf('text/plain',imap_server['body_parts']['1'])
    assert rust_server.head(path,headers=headers).status_code==409
