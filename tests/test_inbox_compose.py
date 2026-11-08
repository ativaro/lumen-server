from test_rust_api import rust_server as rust_server
from test_inbox_tasks import inbox_target as inbox_target
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from uuid import UUID, uuid4

from server import mail_outbound
from test_auth import account
from test_inbox import setup


def test_rich_draft_keeps_paragraphs_and_private_alternative(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(id=str(uuid4()), account_id=cfg['id'], recipients=['to@example.test'],
                bcc=['private@example.test'], subject='Formatted', body='client fallback',
                body_html='<p>Hallo <strong>Lea</strong></p><p></p><p>Bis <em>morgen</em>.</p>')
    response = owner.post('/api/inbox/drafts', json=body)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft['body'] == 'Hallo Lea\n\n\n\nBis morgen.'
    assert draft['body_html'] == body['body_html']
    assert owner.post('/api/inbox/drafts', json=body).status_code == 200
    summary = next(r for r in owner.get('/api/inbox/drafts').json() if r['id'] == body['id'])
    assert 'body' not in summary and 'body_html' not in summary
    size, chunks = mail_outbound.prepare(draft, cfg['address'])
    raw = b''.join(chunks)
    assert len(raw) == size and b'private@example.test' not in raw
    message = BytesParser(policy=policy.default).parsebytes(raw)
    assert '<strong>Lea</strong>' in message.get_body(preferencelist=('html',)).get_content()
    assert 'Hallo Lea\n\n\n\nBis morgen.' in message.get_body(preferencelist=('plain',)).get_content().replace('\r\n', '\n')
    foreign, _ = account()
    assert foreign.get('/api/inbox/drafts/' + body['id']).status_code == 404
    for html in ('<script>alert(1)</script>', '<img src="https://tracker.example.test/">',
                 '<a href="javascript:alert(1)">link</a>'):
        assert owner.post('/api/inbox/drafts', json={**body, 'id': str(uuid4()), 'body_html': html}).status_code == 422


def test_direct_send_has_real_undo_window_and_restore_keeps_draft(monkeypatch, tmp_path, rust_server):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(id=str(uuid4()), account_id=cfg['id'], recipients=['to@example.test'],
                subject='Undo', body='Preserve this draft')
    assert owner.post('/api/inbox/drafts', json=body).status_code == 200
    path = '/api/inbox/drafts/' + body['id']
    approved = owner.post(path + '/approve', json={'revision': 1}).json()
    assert approved['state'] == 'queued'
    assert 5 <= (datetime.fromisoformat(approved['scheduled_at']) - datetime.now(timezone.utc)).total_seconds() <= 9
    from server.inbox_drafts import dispatch
    from fastapi import HTTPException
    import pytest
    with pytest.raises(HTTPException) as error:
        dispatch(UUID(body['id']), user, approved['revision'])
    assert error.value.status_code == 409
    cancelled = owner.post(path + '/cancel', json={'revision': approved['revision']}).json()
    assert cancelled['state'] == 'pending' and cancelled['body'] == body['body']
    trashed = owner.post(path + '/decline', json={'revision': cancelled['revision']}).json()
    assert trashed['state'] == 'declined'
    foreign, _ = account()
    assert foreign.post(path + '/restore', json={'revision': trashed['revision']}).status_code == 404
    restored = owner.post(path + '/restore', json={'revision': trashed['revision']})
    assert restored.status_code == 200, restored.text
    assert restored.json()['state'] == 'pending' and restored.json()['body'] == body['body']
    assert owner.post(path + '/approve', json={'revision': approved['revision']}).status_code == 409


def test_incomplete_recipient_is_saved_but_cannot_be_sent(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(id=str(uuid4()), account_id=cfg['id'], subject='In progress', body='Preserve my words',
                recipient_text={'to': 'lea@', 'cc': '', 'bcc': ''})
    created = owner.post('/api/inbox/drafts', json=body)
    assert created.status_code == 200, created.text
    path = '/api/inbox/drafts/' + body['id']
    assert owner.get(path).json()['recipient_text']['to'] == 'lea@'
    assert owner.post(path + '/approve', json={'revision': 1}).status_code == 422
    changed = owner.put(path, json={**body, 'revision': 1,
                         'recipient_text': {'to': 'Lea Muster <lea@example.test>', 'bcc': 'private@example.test'}})
    assert changed.status_code == 200, changed.text
    assert changed.json()['recipients'] == ['lea@example.test']
    assert changed.json()['bcc'] == ['private@example.test']
    assert owner.post(path + '/approve', json={'revision': 2}).status_code == 200


def test_draft_context_is_private_current_and_has_return_link(monkeypatch, tmp_path):
    from server.db import connection
    from server import inbox_chat
    from fastapi import HTTPException
    import pytest
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(id=str(uuid4()), account_id=cfg['id'], recipients=['lea@example.test'],
                bcc=['private@example.test'], subject='My draft', body='Current writing')
    assert owner.post('/api/inbox/drafts', json=body).status_code == 200
    scope = inbox_chat.Scope(area='drafts', resource=body['id'])
    with connection(user['id']) as db:
        title, value = inbox_chat.source(db, scope, user)
    assert title == body['subject'] and value['body'] == body['body']
    assert 'bcc' not in value and 'private@example.test' not in str(value)
    response = owner.post('/api/inbox/chat', json=dict(area='drafts',resource=body['id'],operation_id=str(uuid4()),prompt='Make this shorter'))
    assert response.status_code == 200, response.text
    assert '?app=inbox&draft=' in response.json()['inbox_context']['url']
    assert owner.get('/api/inbox/drafts/'+body['id']).json()['state'] == 'pending'
    foreign, other = account()
    with connection(other['id']) as db, pytest.raises(HTTPException) as error:
        inbox_chat.source(db, scope, other)
    assert error.value.status_code == 404


def test_trash_retains_attachments_and_restore_makes_them_usable(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body=dict(id=str(uuid4()),account_id=cfg['id'],recipients=['lea@example.test'],subject='Keep attachment',body='Original body')
    owner.post('/api/inbox/drafts',json=body)
    path='/api/inbox/drafts/'+body['id']
    data=b'preserved attachment'
    file=path+'/attachments/'+str(uuid4())
    draft=owner.post(file,params={'revision':1,'name':'proof.txt','size':len(data)},content=data).json()
    removed=owner.post(path+'/decline',json={'revision':draft['revision']})
    assert removed.status_code == 200, removed.text
    assert removed.json()['attachments']==draft['attachments']
    restored=owner.post(path+'/restore',json={'revision':removed.json()['revision']})
    assert restored.status_code==200, restored.text
    assert owner.get(file).content==data


def test_autosave_lost_response_retry_and_sender_change_are_revision_bound(monkeypatch, tmp_path):
    owner, user, cfg=setup(monkeypatch,tmp_path)
    second={**cfg,'id':str(uuid4()),'address':'other@example.test'}
    assert owner.post('/api/inbox/accounts',json=second).status_code==200
    body=dict(id=str(uuid4()),account_id=cfg['id'],subject='Draft',body='First words')
    owner.post('/api/inbox/drafts',json=body)
    path='/api/inbox/drafts/'+body['id']
    change={**body,'account_id':second['id'],'body':'Later words','revision':1}
    changed=owner.put(path,json=change)
    assert changed.status_code==200,changed.text
    assert changed.json()['revision']==2 and changed.json()['account_id']==second['id']
    assert owner.put(path,json=change).json()['revision']==2
    assert owner.put(path,json={**change,'body':'Concurrent edit'}).status_code==409
    foreign, _, other=setup(monkeypatch,tmp_path)
    assert owner.put(path,json={**change,'revision':2,'account_id':other['id']}).status_code==404
    assert foreign.get(path).status_code==404


def test_saved_reply_survives_removed_original_reference(monkeypatch,tmp_path):
    from test_inbox_chat import mail
    from server.db import connection
    owner,user,cfg=setup(monkeypatch,tmp_path)
    original=mail(owner,cfg,monkeypatch)
    compose=owner.get('/api/inbox/messages/'+original['reference_id']+'/compose?mode=reply').json()
    compose.pop('source_attachments', None)
    body={**compose,'id':str(uuid4()),'body':'Keep this reply'}
    assert owner.post('/api/inbox/drafts',json=body).status_code==200
    with connection(user['id']) as db:
        db.execute('DELETE FROM inbox_message_states WHERE id=%s',(original['reference_id'],))
    response=owner.put('/api/inbox/drafts/'+body['id'],json={**body,'revision':1,'body':'Continue without original'})
    assert response.status_code==200,response.text
    assert response.json()['source_id']==original['reference_id']


def test_extended_editor_keeps_lists_links_quotes_in_html_and_plain_alternative():
    from server.mail_document import document
    html='<p><u>Einleitung</u></p><ul><li><p>Punkt A</p></li><li><p>Punkt B</p></li></ul><ol><li><p>Erster</p></li></ol><blockquote><p>Ein Zitat</p></blockquote><p><a href="https://example.test/?a=1&amp;b=2">Quelle</a></p>'
    clean,text=document(html)
    assert clean==html and 'Punkt A\nPunkt B' in text and 'Ein Zitat' in text and 'Quelle' in text
