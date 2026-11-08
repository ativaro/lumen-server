"""Native private drafts keep the existing UI contract and never send during edits."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from server.db import connection
from test_auth import account
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server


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
