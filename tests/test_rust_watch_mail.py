"""Project source selectors use native readers under the project and source grants."""
import pytest
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_api import rust_server as rust_server, auth
from test_projects import collection
from test_auth import account
from accounts import no_quiet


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




def test_native_mail_activation_uses_live_sources_and_permissions(imap_server,rust_server,monkeypatch,tmp_path):
    from test_projects import save
    from test_rust_mail_body import mixed
    from uuid import uuid4
    from database import connection
    mixed(imap_server)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id']
    root=owner.get('/api/projects/'+project).json()['project']
    root=save(owner,project,root,goal='Änderungen im Postfach erkennen.').json()
    selection={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    body={'revision':0,'project_revision':root['revision'],'enabled':True,'source_ids':[selection]}
    path='/api/projects/'+project+'/watch'
    no_quiet(owner)
    response=rust_server.put(path,headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    assert response.json()['enabled'] and response.json()['source_ids']==[selection]
    assert set(imap_server['parts_read'])=={'1','2'}
    identity=str(uuid4())
    personal={'revision':0,'title':'Persönliche Post','prompt':'Wichtige Änderungen erkennen.','enabled':True,'source_ids':[selection]}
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


def mail_proposal(imap_server,monkeypatch,tmp_path,personal):
    """A running task and the proposal it makes of a mailbox folder as a source: for a personal topic or a project."""
    from test_projects import save
    from test_rust_mail_body import mixed
    from rust_tool_fixture import running
    mixed(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    no_quiet(user)
    selected={'kind':'inbox','account_id':cfg['id'],'folder':'INBOX'}
    config={'revision':0,'enabled':True,'prompt':'Notice important mail changes.','source_ids':[selected]}
    task=running(owner,user)
    if personal:
        config['title']='Mail watch'
        return owner,user,task,None,'lumen_observation_propose',{'configuration':config}
    project=collection(owner)['id']
    root=owner.get('/api/projects/'+project).json()['project']
    root=save(owner,project,root,goal='Notice changes in selected mail.').json()
    config['project_revision']=root['revision']
    return owner,user,task,project,'lumen_project_watch_propose',{'project_id':project,'configuration':config}


@pytest.mark.parametrize('personal',[False,True])
def test_a_proposal_waiting_for_the_mailbox_holds_no_lock_on_its_task(imap_server,rust_server,monkeypatch,tmp_path,personal):
    # The mailbox holds its answer back. Meanwhile the run renews its lease as it does every 250 ms: it writes its own
    # task row and waits at most 2 s for it. A proposal that kept the row locked while it waits would fail the run.
    from concurrent.futures import ThreadPoolExecutor
    import tool_dispatch as assistant_tools
    from database import connection
    from uuid import uuid4
    _,_,task,_,name,args=mail_proposal(imap_server,monkeypatch,tmp_path,personal)
    imap_server['blocked']=True
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(assistant_tools.execute,task,name,args,uuid4(),lambda:None)
        assert imap_server['ready'].wait(10)
        with connection() as db:
            db.execute("SET lock_timeout='2s'")
            db.execute("UPDATE tasks SET lease_until=now()+interval '60 seconds' WHERE id=%s",(task['id'],))
        imap_server['release'].set()
        result=pending.result(timeout=20)
    assert result.get('active') is False,result
    assert result['snapshot']['external'][0]['entries']


@pytest.mark.parametrize('personal',[False,True])
def test_native_mail_proposal_reads_sources_before_review(imap_server,rust_server,monkeypatch,tmp_path,personal):
    from test_rust_mail_body import leaf
    import tool_dispatch as assistant_tools
    from database import connection
    from uuid import uuid4
    owner,user,task,project,name,args=mail_proposal(imap_server,monkeypatch,tmp_path,personal)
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
    import service_keys as service_access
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


