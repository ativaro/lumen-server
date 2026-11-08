"""Inbox account and sync metadata use current authority without mail I/O."""
import pytest
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_inbox import setup, SECRET
from test_rust_api import rust_server as rust_server, auth
from test_inbox_sync import mailbox as mailbox


def prepared(request, monkeypatch, tmp_path):
    owner, user, config = setup(monkeypatch, tmp_path)
    return owner, user, config, request.getfixturevalue('rust_server')


def test_settings_keep_existing_envelope_and_allow_inspection_of_revoked_target(request, monkeypatch, tmp_path):
    owner, _, config, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/accounts/' + config['id'] + '/settings'
    actual = native.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path).json()
    assert SECRET not in actual.text and 'config_cipher' not in actual.text
    owner.delete('/api/inbox/targets/' + config['imap_target']).raise_for_status()
    assert native.get(path, headers=auth(owner)).json() == owner.get(path).json()
    other, _ = account()
    assert native.get(path, headers=auth(other)).status_code == 404


def test_settings_edit_is_revision_bound_and_preserves_secret(request, monkeypatch, tmp_path):
    owner, user, config, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/accounts/' + config['id'] + '/settings'
    body = dict(revision=1, title='Persönlich', preferences={'signature': 'Danke\nAlex'})
    result = native.patch(path, headers=auth(owner), json=body)
    assert result.status_code == 200, result.text
    assert result.json() == owner.get('/api/inbox/accounts').json()[0]
    assert result.json()['revision'] == 2 and SECRET not in result.text
    assert native.patch(path, headers=auth(owner), json=body).status_code == 409
    assert native.patch(path, headers=auth(owner), json={**body, 'revision': 2, 'username': 'different'}).status_code == 422
    with connection(user['id']) as db:
        from server.inbox import credentials
        assert credentials(db.execute('SELECT * FROM mail_accounts WHERE id=%s', (config['id'],)).fetchone())['password'] == SECRET


@pytest.mark.parametrize('options', [{'sender_name': 'Bad\nHeader'}, {'signature': 'bad\0'}, {'archive_folder': ''}, {'unknown': True}])
def test_settings_reject_invalid_fields_without_revision_change(request, monkeypatch, tmp_path, options):
    owner, _, config, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/accounts/' + config['id'] + '/settings'
    denied = native.patch(path, headers=auth(owner), json={'title': 'Name', 'revision': 1, 'preferences': options})
    assert denied.status_code == 422, denied.text
    assert owner.get(path).json()['revision'] == 1


def test_sync_status_and_request_match_existing_contract_without_provider_access(request, monkeypatch, tmp_path):
    owner, user, config, native = prepared(request, monkeypatch, tmp_path)
    path = '/api/inbox/accounts/' + config['id'] + '/sync'
    assert native.get(path, headers=auth(owner)).json() == owner.get(path).json()
    result = native.post(path, headers=auth(owner))
    assert result.status_code == 200, result.text
    assert result.json()['requested'] and not result.json()['complete']
    assert native.get(path, headers=auth(owner)).json() == owner.get(path).json()
    with connection(user['id']) as db:
        db.execute("UPDATE inbox_sync_state SET folders='[{\"id\":\"INBOX\",\"name\":\"Inbox\"}]',discovered=now(),requested=false WHERE account_id=%s", (config['id'],))
        db.execute("INSERT INTO inbox_sync_folders(account_id,user_id,folder,complete,validity,uids,checked_at) VALUES(%s,%s,'INBOX',true,7,'{\"10\":true}',now())", (config['id'],user['id']))
    assert native.get(path, headers=auth(owner)).json() == owner.get(path).json()
    for params in ({'visible': 'not-an-id'}, {'folder': 'x'*1401}):
        assert native.get(path, params=params, headers=auth(owner)).status_code == 422
    other, _ = account()
    assert native.get(path, headers=auth(other)).status_code == 404
    assert native.post(path, headers={**auth(owner), 'X-Lumen-CSRF': 'wrong'}).status_code == 403


def test_sync_uid_reset_and_deleted_messages_match_exact_status(request, mailbox):
    from server.inbox_sync import tick
    owner, user, config, messages, versions, _ = mailbox
    native = request.getfixturevalue('rust_server')
    path = '/api/inbox/accounts/' + config['id'] + '/sync'
    native.post(path, headers=auth(owner)).raise_for_status()
    for _ in range(4):
        tick(config['id'], user)
    expected = owner.get(path).json()
    assert expected['complete'] and len(expected['messages']) == 30
    assert native.get(path, headers=auth(owner)).json() == expected
    selected = expected['messages'][0]['reference_id']
    messages['INBOX'].remove(35)
    native.post(path, headers=auth(owner)).raise_for_status()
    tick(config['id'], user)
    tick(config['id'], user)
    query = {'visible': selected}
    assert selected in owner.get(path, params=query).json()['gone']
    assert native.get(path, params=query, headers=auth(owner)).json() == owner.get(path, params=query).json()
    versions['INBOX'] = '2'
    native.post(path, headers=auth(owner)).raise_for_status()
    tick(config['id'], user)
    tick(config['id'], user)
    assert native.get(path, params=query, headers=auth(owner)).json() == owner.get(path, params=query).json()


def test_account_settings_require_current_desktop_grant(request, monkeypatch, tmp_path):
    from test_desktop_inbox import connect
    owner, user, config, native = prepared(request, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ['inbox'])
    path = '/api/inbox/accounts/' + config['id'] + '/settings'
    assert native.get(path, headers=auth(desktop)).json() == owner.get(path).json()
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': []}).raise_for_status()
    assert native.get(path, headers=auth(desktop)).status_code == 403
    assert native.post('/api/inbox/accounts/' + config['id'] + '/sync', headers=auth(desktop)).status_code == 403


def test_native_manual_account_is_idempotent_and_revoke_stops_queued_draft(request, monkeypatch, tmp_path):
    owner, user, config, native = prepared(request, monkeypatch, tmp_path)
    config = {**config,'id':str(uuid4())}
    response = native.post('/api/inbox/accounts',headers=auth(owner),json=config)
    assert response.status_code == 200, response.text
    assert SECRET not in response.text and 'synthetic-user' not in response.text
    assert native.post('/api/inbox/accounts',headers=auth(owner),json=config).json() == response.json()
    assert native.post('/api/inbox/accounts',headers=auth(owner),json={**config,'password':'different'}).status_code == 409
    assert native.post('/api/inbox/accounts',headers=auth(owner),json={**config,'id':str(uuid4()),'password':'bad\n'}).status_code == 422
    assert native.get('/api/inbox/targets',headers=auth(owner)).json() == owner.get('/api/inbox/targets').json()
    draft = owner.post('/api/inbox/drafts',json={'id':str(uuid4()),'account_id':config['id'],'recipients':['to@example.test'],'subject':'Pending','body':'Body'})
    assert draft.status_code == 200, draft.text
    other, _ = account()
    path = '/api/inbox/accounts/'+config['id']
    assert native.delete(path,headers=auth(other)).status_code == 404
    assert native.delete(path,headers=auth(owner)).status_code == 200
    assert native.get(path+'/settings',headers=auth(owner)).status_code == 404
    with connection(user['id']) as db:
        assert db.execute('SELECT config_cipher FROM mail_accounts WHERE id=%s',(config['id'],)).fetchone()['config_cipher'] == ''
        assert db.execute('SELECT state FROM mail_drafts WHERE id=%s',(draft.json()['id'],)).fetchone()['state'] == 'declined'
