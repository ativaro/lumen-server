"""Selective MIME reads against the original API and a real TLS server."""
import base64
import json
import pytest
from test_rust_mail_folders import imap_server as imap_server,mailbox
from test_rust_api import rust_server as rust_server,auth

@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def leaf(mime,body,encoding='8BIT',charset='utf-8',name=None,size=None,attached=False):
    kind,subtype=mime.upper().split('/')
    params=[]
    if charset and kind=='TEXT':params+=['CHARSET',charset]
    if name:params+=['NAME',name]
    quoted=lambda v:json.dumps(v,ensure_ascii=False).encode()
    parameters=b'('+b' '.join(quoted(v) for v in params)+b')' if params else b'NIL'
    disposition=b'("ATTACHMENT" ("FILENAME" '+quoted(name)+b'))' if name else b'("ATTACHMENT" NIL)' if attached else b'NIL'
    return b'('+quoted(kind)+b' '+quoted(subtype)+b' '+parameters+b' NIL NIL '+quoted(encoding)+b' '+str(len(body) if size is None else size).encode()+(b' 1' if kind=='TEXT' else b'')+b' NIL '+disposition+b' NIL NIL)'


def mixed(server):
    plain=base64.b64encode('Grüsse aus dem Testpostfach.\r\n'.encode())
    html=b'<style>not visible</style><p>Hello &amp; bye<br>World<img src="https://images.example.test/photo.png" alt="Picture"></p>'
    server['messages']={1:b'From: Sender <sender@example.test>\r\nTo: Reader <reader@example.test>\r\nSubject: MIME sample\r\nDate: Fri, 6 Nov 2026 10:00:00 +0100\r\n\r\n'}
    server['body_parts']={'1':plain,'2':html,'3':b'must-not-download'}
    server['bodystructure']=b'('+leaf('text/plain',plain,'BASE64')+leaf('text/html',html)+leaf('application/pdf',b'',name='report.pdf',size=100_000_000)+b' "MIXED" NIL NIL NIL NIL)'


def test_selective_mime_matches_existing_read_without_fetching_large_attachment(imap_server,rust_server,monkeypatch,tmp_path):
    mixed(imap_server)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    expected=owner.get(path,params={'validity':7})
    assert expected.status_code==200,expected.text
    imap_server['parts_read']=[]
    actual=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert actual.status_code==200,actual.text
    assert actual.json()==expected.json()
    assert set(imap_server['parts_read'])=={'1','2'}
    assert actual.json()['attachments']==[{'id':0,'name':'report.pdf','size':100_000_000}]


@pytest.mark.parametrize('encoding,charset,raw',[
    ('QUOTED-PRINTABLE','iso-8859-1',b'Gr=FCsse=20aus=20dem=20Postfach'),
    ('8BIT','windows-1252','Grüsse €'.encode('cp1252')),
    ('BASE64','utf-8',base64.b64encode('日本語'.encode())),
])
def test_single_text_part_preserves_charsets(imap_server,rust_server,monkeypatch,tmp_path,encoding,charset,raw):
    imap_server['messages']={1:b'Subject: charset\r\n\r\n'}
    imap_server['body_parts']={'1':raw}
    imap_server['bodystructure']=leaf('text/plain',raw,encoding,charset)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    expected=owner.get(path,params={'validity':7})
    actual=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert expected.status_code==actual.status_code==200,(expected.text,actual.text)
    assert actual.json()==expected.json()


def test_nested_html_fallback_filename_and_images(imap_server,rust_server,monkeypatch,tmp_path):
    html=b'<style>hide</style><p>Read &amp; test<br>Now<img src="https://images.example.test/a#part" alt="A &amp; B"><img src="http://bad.test/a"><script>bad</script>'
    imap_server['messages']={1:b'Subject: HTML\r\n\r\n'}
    imap_server['body_parts']={'1.1':html,'2':b'not downloaded'}
    imap_server['bodystructure']=b'(('+leaf('text/html',html)+b' "ALTERNATIVE" NIL NIL NIL NIL)'+leaf('application/pdf',b'',name='=?UTF-8?B?R3LDvHNzZS5wZGY=?=',size=1000000)+b' "MIXED" NIL NIL NIL NIL)'
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    expected=owner.get(path,params={'validity':7})
    actual=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert expected.status_code==actual.status_code==200,(expected.text,actual.text)
    assert actual.json()==expected.json()
    assert actual.json()['attachments'][0]['name']=='Grüsse.pdf'
    assert actual.json()['body']=='\nRead & test\nNow'


def test_large_body_is_bounded_and_repeated_read_keeps_revision(imap_server,rust_server,monkeypatch,tmp_path):
    raw=b'A'*600000
    imap_server['messages']={1:b'Subject: Long\r\n\r\n'}
    imap_server['body_parts']={'1':raw}
    imap_server['bodystructure']=leaf('text/plain',raw)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    expected=owner.get(path,params={'validity':7})
    actual=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert expected.status_code==actual.status_code==200,(expected.text,actual.text)
    assert actual.json()==expected.json()
    assert len(actual.json()['body'])==120000
    assert actual.json()['truncated'] is True
    again=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert again.json()['reference_revision']==actual.json()['reference_revision']


def test_invalid_or_missing_message_does_not_write_reference(imap_server,rust_server,monkeypatch,tmp_path):
    from database import connection
    mixed(imap_server)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/'
    for uid,validity,status in [(0,7,400),(1,0,400),(1,8,409),(99,7,404)]:
        reply=rust_server.get(path+str(uid),headers=auth(owner),params={'validity':validity})
        assert reply.status_code==status,reply.text
    imap_server['body_parts']['1']=b'@@@@'
    reply=rust_server.get(path+'1',headers=auth(owner),params={'validity':7})
    assert reply.status_code==502,reply.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_body_revocation_during_fetch_discards_content(imap_server,rust_server,monkeypatch,tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from test_auth import account
    from database import connection
    mixed(imap_server)
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    foreign,_=account()
    assert rust_server.get(path,headers=auth(foreign),params={'validity':7}).status_code==404
    imap_server['blocked']=True
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending=executor.submit(rust_server.get,path,headers=auth(owner),params={'validity':7})
        assert imap_server['ready'].wait(2)
        owner.delete('/api/inbox/accounts/'+cfg['id']).raise_for_status()
        imap_server['release'].set()
        reply=pending.result(timeout=3)
    assert reply.status_code==404,reply.text
    assert 'Grüsse' not in reply.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM inbox_message_states WHERE account_id=%s',(cfg['id'],)).fetchone()['n']==0


def test_recursive_mime_has_a_protocol_budget(imap_server,rust_server,monkeypatch,tmp_path):
    mixed(imap_server)
    imap_server['bodystructure']=b'('*200+leaf('text/plain',b'x')+b' "MIXED" NIL NIL NIL NIL)'*200
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    result=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert result.status_code==502,result.text
    assert imap_server.get('parts_read',[])==[]


INVITATION=(b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:parents@example.invalid\r\n'
    b'DTSTART:20261110T180000Z\r\nDTEND:20261110T190000Z\r\nSUMMARY:Elternabend\r\n'
    b'ORGANIZER:mailto:erika@example.invalid\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n')


def multi(kind,*parts):
    return b'('+b''.join(parts)+b' "'+kind+b'" NIL NIL NIL NIL)'


@pytest.mark.parametrize('layout',['outlook','google','attached'])
def test_an_invitation_without_a_file_name_is_a_file_behind_the_others(imap_server,rust_server,monkeypatch,tmp_path,layout):
    plain,html,pdf=b'Come along.',b'<p>Come along.</p>',b'%PDF synthetic'
    encoded=base64.b64encode(INVITATION)
    texts=[leaf('text/plain',plain),leaf('text/html',html)]
    invitation=leaf('text/calendar',encoded,'BASE64')
    imap_server['messages']={1:b'Subject: Invitation\r\n\r\n'}
    if layout=='outlook':
        # The invitation stands before the PDF in the mail; the PDF keeps its number.
        imap_server['bodystructure']=multi(b'MIXED',multi(b'ALTERNATIVE',*texts,invitation),leaf('application/pdf',pdf,name='report.pdf'))
        imap_server['body_parts']={'1.1':plain,'1.2':html,'1.3':encoded,'2':pdf}
        expected=[('report.pdf',len(pdf),pdf),('einladung.ics',len(encoded),INVITATION)]
    elif layout=='google':
        # A named calendar file beside it says the same: one file, not two.
        imap_server['bodystructure']=multi(b'MIXED',multi(b'ALTERNATIVE',*texts,invitation),leaf('application/ics',INVITATION,name='invite.ics'))
        imap_server['body_parts']={'1.1':plain,'1.2':html,'1.3':encoded,'2':INVITATION}
        expected=[('invite.ics',len(INVITATION),INVITATION)]
    else:
        # Already listed as an attachment: it keeps its place and gets the name.
        imap_server['bodystructure']=multi(b'MIXED',texts[0],leaf('text/calendar',encoded,'BASE64',attached=True),leaf('application/pdf',pdf,name='report.pdf'))
        imap_server['body_parts']={'1':plain,'2':encoded,'3':pdf}
        expected=[('einladung.ics',len(encoded),INVITATION),('report.pdf',len(pdf),pdf)]
    owner,_,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    path='/api/inbox/accounts/'+cfg['id']+'/messages/1'
    mail=rust_server.get(path,headers=auth(owner),params={'validity':7})
    assert mail.status_code==200,mail.text
    assert mail.json()['attachments']==[{'id':number,'name':name,'size':size} for number,(name,size,_) in enumerate(expected)]
    assert mail.json()['body']=='Come along.'
    for number,(_,_,content) in enumerate(expected):
        reply=rust_server.get(path+'/attachments/'+str(number),headers=auth(owner),params={'validity':7})
        assert reply.status_code==200,reply.text
        assert reply.content==content
