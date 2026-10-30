from uuid import uuid4
from email import policy
from email.parser import BytesParser
from server.mail_forward import snapshot,content
from server.mail_outbound import prepare
from test_inbox import setup


def test_forward_sanitizes_active_content_and_keeps_layout():
    original=snapshot(dict(body='\n'*100+'Text\n\n\nEnde',body_html='''<html><head><style>table{width:100%}</style></head><body><script>alert(1)</script><form><p>HIDDEN</p></form><table style="color:red"><tr><td><h1>Angebot</h1><img src="https://example.test/p.png" onerror="alert(1)"><a href="javascript:alert(1)">Kein aktiver Link</a></td></tr></table><img src="http://user:pass@example.test/a"><iframe src="https://bad.test"></iframe></body></html>'''))
    assert '<table' in original['body_html'] and '<h1>Angebot</h1>' in original['body_html']
    assert 'https://example.test/p.png' in original['body_html']
    assert not any(value in original['body_html'] for value in ['script','onerror','javascript:','iframe','HIDDEN','user:pass'])
    assert original['body']=='Text\n\nEnde'
    assert 'url' not in snapshot(dict(body_html='<p style="background:url(https://bad.test)">Text</p>'))['body_html']


def test_forward_is_separate_from_comment_and_survives_save_and_mime(monkeypatch,tmp_path,isolated_database):
    client,user,account=setup(monkeypatch,tmp_path)
    source=dict(uid=7,validity='2',folder='INBOX',subject='Angebot',sender='Sender <sender@example.test>',to=account['address'],sent='2026-10-30',body='\n'*40+'Originaltext',body_html='<table><tr><td><strong>Originaltext</strong><img src="https://example.test/a.png"></td></tr></table>',external_images=[dict(src='https://example.test/a.png',alt='Angebot')])
    monkeypatch.setattr('server.mail_transport.inbox',lambda *a,**k:dict(source))
    mail=client.get('/api/inbox/accounts/'+account['id']+'/messages/7?validity=2').json()
    composed=client.get('/api/inbox/messages/'+mail['reference_id']+'/compose?mode=forward').json()
    assert composed['body']=='' and composed['recipients']==[] and '<table>' in composed['forwarded']['body_html']
    payload={k:v for k,v in composed.items() if k not in ('forwarded','source_attachments')}
    payload.update(body='Mein Kommentar',recipients=['reader@example.test'])
    saved=client.post('/api/inbox/drafts',json=payload);assert saved.status_code==200,saved.text
    saved=saved.json();assert saved['forwarded']['body_html']==composed['forwarded']['body_html']
    monkeypatch.setattr('server.mail_transport.inbox',lambda *a,**k:(_ for _ in ()).throw(AssertionError('Snapshot must survive provider outage')))
    updated=client.put('/api/inbox/drafts/'+saved['id'],json={**payload,'revision':saved['revision'],'body':'Weiterer Kommentar'})
    assert updated.status_code==200,updated.text
    assert updated.json()['forwarded']==saved['forwarded']
    mime=BytesParser(policy=policy.default).parsebytes(b''.join(prepare(updated.json(),account['address'])[1]))
    assert 'Weiterer Kommentar' in mime.get_body(preferencelist=('plain',)).get_content()
    html=mime.get_body(preferencelist=('html',)).get_content()
    assert '<table>' in html and 'https://example.test/a.png' in html and 'Weiterer Kommentar' in html
    assert client.post('/api/inbox/drafts',json={**payload,'id':str(uuid4()),'forwarded':saved['forwarded']}).status_code==422
    dropped=client.put('/api/inbox/drafts/'+saved['id'],json={**payload,'revision':updated.json()['revision'],'forward':False})
    assert dropped.status_code==200 and dropped.json()['forwarded'] is None
