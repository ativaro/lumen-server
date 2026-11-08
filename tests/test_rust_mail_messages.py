"""Actual TLS header pages, stable references and current account authority."""
from server.db import connection
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_api import rust_server as rust_server, auth
import pytest

@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def messages(server,count=40):
    server['messages']={n:(f'Subject: Nachricht {n}\r\nFrom: =?utf-8?q?J=C3=B6rg?= <sender@example.test>\r\nTo: Reader <reader@example.test>\r\nDate: Fri, 6 Nov 2026 09:30:00 +0100\r\nMessage-ID: <message-{n}@example.test>\r\n\r\n').encode() for n in range(1,count+1)}


def test_header_pages_match_existing_api_and_keep_reference_versions(imap_server,rust_server,monkeypatch,tmp_path):
    messages(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages'
    expected=owner.get(path)
    assert expected.status_code==200,expected.text
    first=rust_server.get(path,headers=auth(owner))
    assert first.status_code==200,first.text
    assert first.json()==expected.json(), {key:(first.json()["messages"][0].get(key),expected.json()["messages"][0].get(key)) for key in first.json()["messages"][0] if first.json()["messages"][0].get(key)!=expected.json()["messages"][0].get(key)}
    assert first.json()['before']==11 and len(first.json()['messages'])==30
    assert all(v['sender']=='Jörg <sender@example.test>' for v in first.json()['messages'])
    second=rust_server.get(path,headers=auth(owner),params={'before':11})
    assert second.status_code==200,second.text
    assert second.json()==owner.get(path,params={'before':11}).json()
    assert second.json()['before'] is None and len(second.json()['messages'])==10
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==40
    assert not {b'STORE',b'APPEND',b'EXPUNGE'} & set(imap_server['verbs'])


def test_folder_metadata_shares_one_login_and_header_batch(imap_server,rust_server,monkeypatch,tmp_path):
    messages(imap_server,3)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages'
    expected=owner.get(path,params={'include_folders':'true'})
    assert expected.status_code==200,expected.text
    before=imap_server['logins'],imap_server['lists'],imap_server['fetches']
    value=rust_server.get(path,headers=auth(owner),params={'include_folders':'true'})
    assert value.status_code==200,value.text
    assert value.json()==expected.json()
    assert (imap_server['logins'],imap_server['lists'],imap_server['fetches'])==tuple(n+1 for n in before)
    imap_server['count']=201
    expected=owner.get(path,params={'include_folders':'true'})
    value=rust_server.get(path,headers=auth(owner),params={'include_folders':'true'})
    assert value.status_code==200,value.text
    assert value.json()==expected.json() and value.json()['truncated']



def test_bad_identity_or_header_cannot_publish_partial_references(imap_server,rust_server,monkeypatch,tmp_path):
    from test_auth import account
    messages(imap_server,2)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages'
    other,_=account()
    assert rust_server.get(path,headers=auth(other)).status_code==404
    for query in ({'folder':'%%%'},{'before':1},{'search':'a\nb'}):
        before=imap_server['logins']
        assert rust_server.get(path,headers=auth(owner),params=query).status_code in (400,422)
        assert imap_server['logins']==before
    imap_server['wrong_uid']=True
    assert rust_server.get(path,headers=auth(owner)).status_code==502
    imap_server['wrong_uid']=False
    imap_server['messages'][2]=b'Subject: '+b'x'*12001+b'\r\n\r\n'
    assert rust_server.get(path,headers=auth(owner)).status_code==502
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_revoke_during_header_read_blocks_publication(imap_server,rust_server,monkeypatch,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    messages(imap_server,2)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages'
    imap_server['blocked']=True
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(rust_server.get,path,headers=auth(owner))
        assert imap_server['ready'].wait(2)
        try:
            assert rust_server.get(path,headers=auth(owner)).status_code==429
            owner.delete('/api/inbox/accounts/'+cfg['id']).raise_for_status()
        finally:
            imap_server['release'].set()
        value=pending.result(timeout=3)
    assert value.status_code==404,value.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_cached_images_reminders_and_header_syntax_survive_read(imap_server,rust_server,monkeypatch,tmp_path):
    from psycopg.types.json import Jsonb
    syntaxes=[
        '"Jane Doe" <jane@example.test>',
        '"Doe, Jane" <jane@example.test>',
        'Friends: Alice <a@example.test>, Bob <b@example.test>;',
        '=?utf-8?q?Doe=2C_Jane?= <jane@example.test>',
        'Alice\t<alice@example.test>',
    ]
    imap_server['messages']={i:(f'From: {value}\r\nSubject: Syntax {i}\r\nDate: Fri, 6 Nov 2026 09:30:00 -0000\r\n\r\n').encode() for i,value in enumerate(syntaxes,1)}
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages'
    owner.get(path).raise_for_status()
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_message_states SET metadata=metadata||%s,snoozed_until='2026-11-20T10:11:12.1Z',followup_at='2026-11-21T10:11:12.2Z',wait_for_reply=true WHERE account_id=%s AND uid=1",(Jsonb({'external_images':[{'src':'https://image.example.test/image.png','alt':'Existing metadata'}]}),cfg['id']))
    expected=owner.get(path).json()
    value=rust_server.get(path,headers=auth(owner))
    assert value.status_code==200,value.text
    assert value.json()==expected,[(a,b) for a,b in zip(value.json()['messages'],expected['messages']) if a!=b]
