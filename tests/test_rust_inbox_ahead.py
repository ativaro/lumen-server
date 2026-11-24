"""Listed messages are read ahead together in one mailbox session, with the rights of reading each alone."""
from uuid import uuid4

from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_body import leaf
from test_rust_mail_folders import mailbox, imap_server as imap_server


def test_messages_read_ahead_share_one_mailbox_session(imap_server,request,monkeypatch,tmp_path):
    body=b'Read ahead body.'
    imap_server['messages']={1:b'Subject: First\r\nFrom: a@example.test\r\n\r\n',2:b'Subject: Second\r\nFrom: b@example.test\r\n\r\n'}
    imap_server['body_parts']={'1':body}
    imap_server['bodystructure']=leaf('text/plain',body)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    listed=native.get('/api/inbox/accounts/'+cfg['id']+'/messages',headers=auth(owner),params={'folder':'INBOX'})
    assert listed.status_code==200,listed.text
    ids=[row['reference_id'] for row in listed.json()['messages']]
    assert len(ids)==2
    logins,verbs=imap_server['logins'],len(imap_server['verbs'])
    ahead=native.get('/api/inbox/messages/ahead',headers=auth(owner),params={'ids':','.join(ids)})
    assert ahead.status_code==200,ahead.text
    found=ahead.json()['messages']
    assert sorted(row['subject'] for row in found)==['First','Second']
    assert {row['reference_id'] for row in found}==set(ids) and all(row['body']==body.decode() for row in found)
    assert imap_server['logins']==logins+1
    assert b'STORE' not in imap_server['verbs'][verbs:]
    alone=native.get('/api/inbox/messages/'+ids[0],headers=auth(owner))
    assert alone.status_code==200,alone.text
    assert alone.json()==next(row for row in found if row['reference_id']==ids[0])
    foreign,_=account()
    path='/api/inbox/messages/ahead'
    assert native.get(path,headers=auth(foreign),params={'ids':ids[0]}).status_code==404
    assert native.get(path,headers=auth(owner),params={'ids':str(uuid4())}).status_code==404
    assert native.get(path,headers=auth(owner),params={'ids':'no-id'}).status_code==422
    assert native.get(path,headers=auth(owner),params={'ids':','.join(ids[:1]*9)}).status_code==422
