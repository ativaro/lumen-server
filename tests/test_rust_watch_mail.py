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
