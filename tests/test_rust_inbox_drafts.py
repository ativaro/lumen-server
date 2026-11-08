"""Native private drafts keep the existing UI contract and never send during edits."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from server.db import connection
from test_auth import account
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_folders import imap_server as imap_server, mailbox


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def prepared(request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    data = dict(id=str(uuid4()), account_id=cfg['id'], recipients=['to@example.test'],
                cc=['cc@example.test'], bcc=['hidden@example.test'], subject='Draft', body='Private body')
    reply = owner.post('/api/inbox/drafts', json=data)
    reply.raise_for_status()
    return owner, user, cfg, data, request.getfixturevalue('rust_server')


def test_metadata_and_details_match_existing_reader(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/drafts/' + data['id']
    image = str(uuid4())
    with connection(user['id']) as db:
        details = dict(attachments=[dict(id=image, name='image.png', size=7)], image_types={image:'image/png'},
                       inline_images={image:True}, attachment_sources={image:{'type':'drive'}},
                       cc=data['cc'], bcc=data['bcc'], body_html='<p>Private HTML</p>', forwarded={})
        db.execute('UPDATE mail_drafts SET details=%s WHERE id=%s', (Jsonb(details), data['id']))
    expected = owner.get(path).json()
    assert native.get(path, headers=auth(owner)).json() == expected
    listing = native.get('/api/inbox/drafts', headers=auth(owner))
    assert listing.status_code == 200, listing.text
    assert listing.json() == owner.get('/api/inbox/drafts').json()
    assert 'Private body' not in listing.text and 'Private HTML' not in listing.text
    foreign, _ = account()
    assert native.get(path, headers=auth(foreign)).status_code == 404
    assert native.get('/api/inbox/drafts', headers=auth(foreign)).json() == []


def test_state_changes_are_revision_bound_and_restore_requires_account(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/drafts/' + data['id']
    for suffix, revision in [('decline',1), ('restore',2)]:
        reply = native.post(path+'/'+suffix, headers=auth(owner), json={'revision':revision})
        assert reply.status_code == 200, reply.text
        assert reply.json() == owner.get(path).json()
        assert reply.json()['revision'] == revision+1
        assert native.post(path+'/'+suffix, headers=auth(owner), json={'revision':revision}).status_code == 409
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET state='queued',scheduled_at=now(),approved_revision=revision WHERE id=%s", (data['id'],))
    reply = native.post(path+'/cancel', headers=auth(owner), json={'revision':3})
    assert reply.status_code == 200 and reply.json()['state'] == 'pending'
    assert reply.json()['scheduled_at'] is None
    with connection(user['id']) as db:
        assert db.execute('SELECT approved_revision FROM mail_drafts WHERE id=%s', (data['id'],)).fetchone()['approved_revision'] is None
    native.post(path+'/decline', headers=auth(owner), json={'revision':4}).raise_for_status()
    owner.delete('/api/inbox/accounts/' + cfg['id']).raise_for_status()
    assert native.post(path+'/restore', headers=auth(owner), json={'revision':5}).status_code == 404


def test_competing_actions_csrf_and_expired_sending(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/drafts/' + data['id']
    bad = {**auth(owner), 'X-Lumen-CSRF':'wrong'}
    assert native.post(path+'/decline', headers=bad, json={'revision':1}).status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _:native.post(path+'/decline', headers=auth(owner), json={'revision':1}), range(2)))
    assert sorted(r.status_code for r in replies) == [200,409]
    native.post(path+'/restore', headers=auth(owner), json={'revision':2}).raise_for_status()
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET state='sending',started=now()-interval '3 minutes' WHERE id=%s", (data['id'],))
    result = native.get('/api/inbox/drafts', headers=auth(owner))
    assert result.status_code == 200 and result.json()[0]['state'] == 'uncertain'
    assert native.post(path+'/cancel', headers=auth(owner), json={'revision':3}).status_code == 409


def test_metadata_pages_exclude_bodies_and_foreign_cursors(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    with connection(user['id']) as db:
        db.execute("INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,details) SELECT gen_random_uuid(),user_id,data_owner,account_id,recipients,subject,repeat('Large private body',1000),details FROM mail_drafts CROSS JOIN generate_series(1,100) WHERE id=%s", (data['id'],))
    first = native.get('/api/inbox/drafts', headers=auth(owner)).json()
    second = native.get('/api/inbox/drafts', headers=auth(owner), params={'before':first[-1]['id']}).json()
    assert len(first) == 100 and len(second) == 1
    assert len({row['id'] for row in first+second}) == 101
    assert all('body' not in row and 'body_html' not in row for row in first+second)
    foreign, _ = account()
    assert native.get('/api/inbox/drafts', headers=auth(foreign), params={'before':data['id']}).status_code == 404


def test_restore_and_account_revocation_do_not_deadlock(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/drafts/' + data['id']
    native.post(path+'/decline', headers=auth(owner), json={'revision':1}).raise_for_status()
    with ThreadPoolExecutor(max_workers=2) as pool:
        restore = pool.submit(native.post, path+'/restore', headers=auth(owner), json={'revision':2})
        revoke = pool.submit(native.delete, '/api/inbox/accounts/'+cfg['id'], headers=auth(owner))
        assert restore.result(timeout=3).status_code in (200,404)
        revoke.result(timeout=3).raise_for_status()
    assert native.get(path, headers=auth(owner)).json()['state'] == 'declined'


def test_native_autosave_rich_body_and_lost_response(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    data = {**data, 'id':str(uuid4()), 'body_html':'<p>Hallo <strong>Lea</strong></p><p>Bis morgen.</p>'}
    response = native.post('/api/inbox/drafts', headers=auth(owner), json=data)
    assert response.status_code == 200, response.text
    path = '/api/inbox/drafts/' + data['id']
    assert response.json() == owner.post('/api/inbox/drafts', json=data).json()
    assert response.json()['body'] == 'Hallo Lea\n\nBis morgen.'
    assert native.post('/api/inbox/drafts', headers=auth(owner), json=data).json() == response.json()
    change = {**data, 'revision':1, 'body_html':'<p><em>Neue Fassung</em></p>'}
    edited = native.put(path, headers=auth(owner), json=change)
    assert edited.status_code == 200, edited.text
    assert edited.json()['revision'] == 2 and edited.json()['body'] == 'Neue Fassung'
    assert native.put(path, headers=auth(owner), json=change).json() == edited.json()
    assert owner.put(path, json=change).json() == edited.json()
    assert native.put(path, headers=auth(owner), json={**change,'revision':2147483647}).status_code == 409
    assert native.put(path, headers=auth(owner), json={**change,'id':str(uuid4())}).status_code == 400
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda text:native.put(path, headers=auth(owner), json={**change,'revision':2,'body_html':f'<p>{text}</p>'}),['one','two']))
    assert sorted(row.status_code for row in responses) == [200,409]


def test_recipient_text_is_preserved_and_invalid_html_never_saved(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    data = {**data,'id':str(uuid4()),'recipient_text':{'to':'lea@'}}
    response = native.post('/api/inbox/drafts',headers=auth(owner),json=data)
    assert response.status_code == 200, response.text
    assert response.json()['recipients'] == [] and response.json()['recipient_text']['to'] == 'lea@'
    with connection(user['id']) as db:
        assert not db.execute('SELECT details FROM mail_drafts WHERE id=%s',(data['id'],)).fetchone()['details']['recipients_valid']
    change={**data,'revision':1,'recipient_text':{'to':'Lea Muster <lea@example.test>','bcc':'private@example.test'}}
    updated=native.put('/api/inbox/drafts/'+data['id'],headers=auth(owner),json=change)
    assert updated.status_code == 200, updated.text
    assert updated.json()['recipients'] == ['lea@example.test'] and updated.json()['bcc'] == ['private@example.test']
    assert owner.put('/api/inbox/drafts/'+data['id'],json=change).json() == updated.json()
    for html in ["<script>bad()</script>","<a href='javascript:bad()'>x</a>",f"<img src='cid:{uuid4()}@lumen.invalid'>"]:
        bad={**data,'id':str(uuid4()),'body_html':html}
        assert native.post('/api/inbox/drafts',headers=auth(owner),json=bad).status_code == 422
        assert owner.get('/api/inbox/drafts/'+bad['id']).status_code == 404


def test_saved_reply_can_be_edited_after_original_removal(request, monkeypatch, tmp_path):
    from test_inbox_chat import mail
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    source=mail(owner,cfg,monkeypatch)
    body={**data,'id':str(uuid4()),'source_id':source['reference_id']}
    saved=native.post('/api/inbox/drafts',headers=auth(owner),json=body)
    assert saved.status_code == 200, saved.text
    with connection(user['id']) as db:
        db.execute('DELETE FROM inbox_message_states WHERE id=%s',(source['reference_id'],))
    result=native.put('/api/inbox/drafts/'+body['id'],headers=auth(owner),json={**body,'revision':1,'body':'Kept reply'})
    assert result.status_code == 200, result.text
    assert result.json()['body'] == 'Kept reply' and result.json()['source_id'] == source['reference_id']


def test_forward_keeps_original_layout_and_retries_without_provider_read(imap_server, request, monkeypatch, tmp_path):
    from test_rust_mail_body import mixed
    from server.mail_forward import snapshot
    mixed(imap_server)
    owner, user, cfg, _ = mailbox(imap_server,monkeypatch,tmp_path)
    source=owner.get('/api/inbox/accounts/'+cfg['id']+'/messages/1',params={'validity':7}).json()
    native=request.getfixturevalue('rust_server')
    data=dict(id=str(uuid4()),account_id=cfg['id'],recipients=['next@example.test'],subject='Fwd',body='Comment',source_id=source['reference_id'],forward=True)
    saved=native.post('/api/inbox/drafts',headers=auth(owner),json=data)
    assert saved.status_code == 200, saved.text
    assert saved.json()['forwarded'] == snapshot(source)
    count=imap_server['logins']
    assert native.post('/api/inbox/drafts',headers=auth(owner),json=data).json() == saved.json()
    assert imap_server['logins'] == count
    imap_server['messages'].clear()
    result=native.put('/api/inbox/drafts/'+data['id'],headers=auth(owner),json={**data,'revision':1,'body':'Changed comment'})
    assert result.status_code == 200, result.text
    assert result.json()['forwarded'] == saved.json()['forwarded']


def test_sender_change_preserves_owner_and_calendar_binding(request, monkeypatch, tmp_path):
    owner, user, cfg, data, native = prepared(request, monkeypatch, tmp_path)
    second={**cfg,'id':str(uuid4()),'address':'second@example.test'}
    owner.post('/api/inbox/accounts',json=second).raise_for_status()
    change={**data,'account_id':second['id'],'revision':1}
    path='/api/inbox/drafts/'+data['id']
    response=native.put(path,headers=auth(owner),json=change)
    assert response.status_code == 200, response.text
    assert response.json()['account_id'] == second['id'] and response.json()['revision'] == 2
    assert native.put(path,headers=auth(owner),json=change).json() == response.json()
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET details=details||%s WHERE id=%s",(Jsonb({'calendar':{'event':str(uuid4())}}),data['id']))
    assert native.put(path,headers=auth(owner),json={**data,'revision':2}).status_code == 409
    foreign, other, foreign_cfg=setup(monkeypatch,tmp_path)
    assert native.put(path,headers=auth(owner),json={**data,'account_id':foreign_cfg['id'],'revision':2}).status_code == 404
    assert native.post('/api/inbox/drafts',headers=auth(foreign),json={**data,'account_id':foreign_cfg['id']}).status_code == 409
