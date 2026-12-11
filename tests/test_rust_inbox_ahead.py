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
    assert imap_server['logins']==logins,'the session of the list is used again'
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


def listed(native, owner, cfg, **params):
    response = native.get('/api/inbox/accounts/' + cfg['id'] + '/messages', headers=auth(owner), params={'folder': 'INBOX', **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_first_five_come_with_the_list_and_stay_unread(imap_server, request, monkeypatch, tmp_path):
    body = b'Fertig zum Lesen.'
    imap_server['messages'] = {uid: f'Subject: Mail {uid}\r\nFrom: m{uid}@example.test\r\n\r\n'.encode() for uid in range(1, 8)}
    imap_server['body_parts'] = {'1': body}
    imap_server['bodystructure'] = leaf('text/plain', body)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = request.getfixturevalue('rust_server')
    logins, verbs = imap_server['logins'], len(imap_server['verbs'])
    page = listed(native, owner, cfg, ahead=5)
    assert imap_server['logins'] == logins + 1, 'list and content share one mailbox session'
    assert [row['uid'] for row in page['messages']] == [7, 6, 5, 4, 3, 2, 1]
    ahead = page['ahead']
    assert [row['uid'] for row in ahead] == [7, 6, 5, 4, 3] and all(row['body'] == body.decode() for row in ahead)
    # Two commands for the five, not two each; each is a complete row like a single read, with the same revision.
    assert imap_server['verbs'][verbs:].count(b'UID') == 4
    for row, header in zip(ahead, page['messages']):
        assert {key: row[key] for key in header} == header
    alone = native.get('/api/inbox/messages/' + ahead[4]['reference_id'], headers=auth(owner))
    assert alone.status_code == 200 and alone.json() == ahead[4]
    # Reading ahead marks nothing read: the synthetic mailbox keeps even UIDs unseen, and they stay so.
    assert b'STORE' not in imap_server['verbs'] and 'changes' not in imap_server
    assert [row['unread'] for row in ahead] == [False, True, False, True, False]
    assert [row['unread'] for row in listed(native, owner, cfg)['messages'][:5]] == [False, True, False, True, False]
    assert 'ahead' not in listed(native, owner, cfg) and 'ahead' not in listed(native, owner, cfg, ahead=0)
    too_many = native.get('/api/inbox/accounts/' + cfg['id'] + '/messages', headers=auth(owner), params={'folder': 'INBOX', 'ahead': 6})
    assert too_many.status_code == 400


def test_list_reads_ahead_only_as_much_text_as_its_limit(imap_server, request, monkeypatch, tmp_path):
    body = b'x' * (512 * 1024)
    imap_server['messages'] = {uid: f'Subject: Gross {uid}\r\nFrom: m{uid}@example.test\r\n\r\n'.encode() for uid in range(1, 7)}
    imap_server['body_parts'] = {'1': body}
    imap_server['bodystructure'] = leaf('text/plain', body, encoding='7BIT')
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = request.getfixturevalue('rust_server')
    page = listed(native, owner, cfg, ahead=5)
    # 2 MiB of text: four mails of 512 KiB; attachments are never part of it.
    assert len(page['messages']) == 6 and [row['uid'] for row in page['ahead']] == [6, 5, 4, 3]
    assert imap_server['parts_read'] == ['1'] * 4
    rest = native.get('/api/inbox/messages/ahead', headers=auth(owner), params={'ids': page['messages'][4]['reference_id']})
    assert rest.status_code == 200 and rest.json()['messages'][0]['body'] == page['ahead'][0]['body'] and page['ahead'][0]['truncated']


def test_a_new_mail_moves_into_the_first_five(imap_server, request, monkeypatch, tmp_path):
    body = b'Neu im Postfach.'
    imap_server['messages'] = {uid: f'Subject: Mail {uid}\r\nFrom: m{uid}@example.test\r\n\r\n'.encode() for uid in range(1, 7)}
    imap_server['body_parts'] = {'1': body}
    imap_server['bodystructure'] = leaf('text/plain', body)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = request.getfixturevalue('rust_server')
    assert [row['uid'] for row in listed(native, owner, cfg, ahead=5)['ahead']] == [6, 5, 4, 3, 2]
    imap_server['messages'][8] = b'Subject: Eben angekommen\r\nFrom: neu@example.test\r\n\r\n'
    ahead = listed(native, owner, cfg, ahead=5)['ahead']
    assert [row['uid'] for row in ahead] == [8, 6, 5, 4, 3] and ahead[0]['subject'] == 'Eben angekommen'
    assert ahead[0]['unread'] is True and listed(native, owner, cfg)['messages'][0]['unread'] is True
