"""Provider search keeps filtering, opaque cursors, and current mailbox authority."""
import base64
import json

from test_rust_api import rust_server as rust_server, auth
from test_rust_mail_folders import imap_server as imap_server, mailbox
from test_rust_mail_messages import messages


def test_native_search_pages_and_filters_match_original(imap_server, request, monkeypatch, tmp_path):
    messages(imap_server,40)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    path='/api/inbox/accounts/'+cfg['id']+'/search'
    filters={'folder':'INBOX','query':'Angebot "special"','sender':'from@example.test','recipient':'to@example.test','after_date':'2026-01-02','before_date':'2026-12-03','status':'unread','flagged':'true'}
    first=native.get(path,headers=auth(owner),params=filters)
    assert first.status_code==200,first.text
    assert first.json()==owner.get(path,params=filters).json()
    assert len(first.json()['messages'])==30 and first.json()['next']
    command=imap_server['searches'][-2]
    for expected in (b'CHARSET UTF-8',b'TEXT "Angebot \\"special\\""',b'FROM "from@example.test"',b'TO "to@example.test"',b'SINCE 02-Jan-2026',b'BEFORE 03-Dec-2026',b'UNSEEN',b'FLAGGED'):
        assert expected in command
    second=native.get(path,headers=auth(owner),params={**filters,'cursor':first.json()['next']})
    assert second.status_code==200,second.text
    assert second.json()==owner.get(path,params={**filters,'cursor':first.json()['next']}).json()
    assert len(second.json()['messages'])==10 and second.json()['next'] is None


def test_native_search_rejects_bad_cursor_and_reset_before_publishing(imap_server, request, monkeypatch, tmp_path):
    messages(imap_server,5)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    native=request.getfixturevalue('rust_server')
    path='/api/inbox/accounts/'+cfg['id']+'/search'
    invalid=[{'cursor':'bad'}, {'cursor':base64.urlsafe_b64encode(json.dumps(['INBOX',1,'7']).encode()).decode()}, {'query':'bad\nvalue'},{'status':'invalid'},{'after_date':'2026-02-02','before_date':'2026-01-01'}, {'after_date':'0000-01-01'}]
    for query in invalid:
        before=imap_server['logins']
        assert native.get(path,headers=auth(owner),params=query).status_code==422
        assert imap_server['logins']==before
    cursor=base64.urlsafe_b64encode(json.dumps(['INBOX',4,'8']).encode()).decode()
    assert native.get(path,headers=auth(owner),params={'folder':'INBOX','cursor':cursor}).status_code==409
    owner.delete('/api/inbox/accounts/'+cfg['id']).raise_for_status()
    assert native.get(path,headers=auth(owner)).status_code==404
