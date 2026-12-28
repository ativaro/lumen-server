"""Native mail target allow-list writes and explicit text-only mail analyses."""
import json
from uuid import uuid4

from database import connection
from test_auth import account
from test_desktop_inbox import connect
from test_rust_api import auth, rust_server as rust_server
from test_rust_inbox_handoffs import prepared
from test_rust_mail_folders import imap_server as imap_server


def test_native_target_writes_are_admin_only_and_reject_internal_addresses(rust_server):
    owner, user = account()
    other, _ = account()
    body = dict(host='192.0.2.10', port=993, protocol='imap')
    assert rust_server.post('/api/inbox/targets', headers=auth(other), json=body).status_code == 403
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    for invalid in (dict(body, host='127.0.0.1'), dict(body, host='169.254.1.1'), dict(body, protocol='caldav', tls='starttls'),
                    dict(body, port=0), dict(body, host='bad host'), dict(body, extra=True)):
        assert rust_server.post('/api/inbox/targets', headers=auth(owner), json=invalid).status_code in (400, 422), invalid
    created = rust_server.post('/api/inbox/targets', headers=auth(owner), json=dict(body, host='192.0.2.10.'))
    assert created.status_code == 200, created.text
    row = created.json()
    assert row['host'] == '192.0.2.10' and row['tls'] == 'ssl' and row['revoked'] is False
    assert rust_server.post('/api/inbox/targets', headers=auth(owner), json=body).json()['id'] == row['id']
    assert rust_server.delete('/api/inbox/targets/' + row['id'], headers=auth(other)).status_code == 403
    assert rust_server.delete('/api/inbox/targets/' + row['id'], headers=auth(owner)).json() == {'ok': True}
    assert all(t['id'] != row['id'] for t in rust_server.get('/api/inbox/targets', headers=auth(owner)).json())
    blocked = rust_server.post('/api/inbox/targets', headers=auth(owner), json=body)
    assert blocked.status_code == 403 and 'Dieses Mailziel ist nicht freigegeben.' in blocked.text
    assert all(t['id'] != row['id'] for t in rust_server.get('/api/inbox/targets', headers=auth(owner)).json())
    approval = dict(body, reapprove=True)
    assert rust_server.post('/api/inbox/targets', headers=auth(other), json=approval).status_code == 403
    assert rust_server.post('/api/inbox/targets', headers=auth(owner), json=approval).json()['revoked'] is False
    assert rust_server.post('/api/inbox/targets', headers=auth(owner), json=body).json()['id'] == row['id']


def test_native_analysis_is_text_only_idempotent_and_fenced_by_device(imap_server, request, monkeypatch, tmp_path):
    owner, user, _, native, source = prepared(request, imap_server, monkeypatch, tmp_path)
    device, client = connect(owner, user)
    path = '/api/inbox/messages/' + source['reference_id'] + '/analyses'
    body = dict(operation_id=str(uuid4()), purpose='steps')
    result = client.post(path, json=body)
    assert result.status_code == 200, result.text
    value = result.json()
    assert value['purpose'] == 'steps' and value['state'] == 'queued' and value['message_id'] == source['reference_id']
    assert client.post(path, json=body).json()['task_id'] == value['task_id']
    assert client.post(path, json=dict(body, purpose='reply')).status_code == 409
    with connection(user['id']) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (value['task_id'],)).fetchone()
        row = db.execute('SELECT * FROM inbox_mail_analyses WHERE id=%s', (body['operation_id'],)).fetchone()
    assert task['kind'] == 'text_transform' and not task['tools_enabled'] and task['tool_device_id'] is None
    assert task['asked'] is True, 'an analysis she asks for is hers'
    assert task['attachments'] == [] and task['context_ids'] == [] and source['body'] in task['prompt']
    assert task['prompt'].startswith('Welche konkreten nächsten Schritte') and str(row['original_device']) == device['id']
    assert [a['id'] for a in client.get(path).json()] == [body['operation_id']]
    # A model that takes nothing for now: the analysis says why, as its task does.
    note = dict(state='waiting', until='2026-12-26T12:00:00Z', quote='Overloaded')
    with connection() as db:
        db.execute('UPDATE tasks SET engine_trace=%s WHERE id=%s', (json.dumps(dict(provider=note)), value['task_id']))
    assert client.get(path).json()[0]['engine_trace'] == dict(provider=note)
    foreign, _ = account()
    assert native.get(path, headers=auth(foreign)).status_code == 404
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['inbox', 'tasks']})
    listed = native.get(path, headers=auth(owner)).json()
    assert listed == [dict(id=body['operation_id'], purpose='steps', state='unavailable', result=None,
                           error='Die ursprüngliche Inbox-Gerätefreigabe wurde geändert oder entzogen.')]
    browser = native.post(path, headers=auth(owner), json=dict(operation_id=str(uuid4())))
    assert browser.status_code == 200 and browser.json()['purpose'] == 'summary'


def test_inbox_chat_and_analyses_prove_the_session_before_judging_the_request(rust_server):
    # Anonymous callers get 401, not a framework message about a missing query field or a malformed id.
    for method, path in (("GET", "/api/inbox/chat"), ("POST", "/api/inbox/chat/not-an-id/save"),
                         ("POST", "/api/inbox/chat/not-an-id/undo"), ("GET", "/api/inbox/messages/not-an-id/analyses"),
                         ("DELETE", "/api/inbox/targets/not-an-id")):
        response = rust_server.request(method, path, headers={"Origin": "http://testserver"}, json={})
        assert response.status_code == 401, (method, path, response.text)


def test_mail_discovery_requires_target_rights_and_only_a_domain(rust_server):
    owner, user = account()
    path = '/api/inbox/targets/discover'
    assert rust_server.post(path, headers=auth(owner), json={'domain': 'mail.example'}).status_code == 403
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    for domain in ('127.0.0.1', 'localhost', 'mail.local', '192.168.1.2', 'user@mail.example',
                   'mail.example/path', 'example.org:80', '127.1', 'host..example'):
        assert rust_server.post(path, headers=auth(owner), json={'domain': domain}).status_code == 422
    assert rust_server.post(path, headers=auth(owner),
                            json={'domain': 'mail.example', 'password': 'fixture'}).status_code == 422
