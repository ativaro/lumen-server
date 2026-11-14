"""The native paired MCP endpoint keeps the catalogue, wire format, grants and results."""
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from mcp.server.transport_security import TransportSecuritySettings

from rust_tool_fixture import drive_tools as drive_tools
from server import mcp
from server.devices import token_user
from test_auth import account
from test_inbox_contacts import person

from test_rust_mail_folders import imap_server as imap_server  # noqa: E402,F401

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")
HEADERS = {'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18'}


def pair(owner, capabilities):
    response = owner.post('/api/devices', json={'name': 'Native MCP', 'capabilities': capabilities})
    assert response.status_code == 200, response.text
    return response.json()


def post(native, device, message, **headers):
    return native.post('/mcp/', json=message, headers={**HEADERS, 'Authorization': 'Bearer ' + device['token'], **headers})


def call(native, device, name, arguments=None):
    response = post(native, device, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                     'params': {'name': name, 'arguments': arguments or {}}})
    assert response.status_code == 200, response.text
    return response.json()['result']


def blocks(result):
    assert result['isError'] is False, result
    return [json.loads(b['text']) for b in result['content']]


def value(result):
    [item] = blocks(result)
    return item


def python(device):
    transport = mcp.server.streamable_http_app(streamable_http_path='/', stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=['testserver'], allowed_origins=[]))
    mcp.caller.set(token_user(device['token']))
    return TestClient(transport)


def test_catalogue_and_protocol_match_the_python_server(rust_server):
    owner, _ = account()
    device = pair(owner, ['tasks'])
    messages = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18',
            'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}},
        {'jsonrpc': '2.0', 'id': 'a', 'method': 'initialize', 'params': {'protocolVersion': '2030-01-01',
            'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'}}},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'initialize', 'params': {}},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'},
        {'jsonrpc': '2.0', 'id': 4, 'method': 'ping', 'params': {}},
        {'jsonrpc': '2.0', 'id': 5, 'method': 'prompts/list'},
        {'jsonrpc': '2.0', 'id': 6, 'method': 'resources/list'},
        {'jsonrpc': '2.0', 'id': 7, 'method': 'resources/templates/list'},
        {'jsonrpc': '2.0', 'id': 8, 'method': 'logging/setLevel', 'params': {'level': 'info'}},
        {'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': {'name': 'lumen_missing'}},
        {'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call'},
        {'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call', 'params': {'name': 'lumen_server_projects',
            'arguments': {'query': 'x' * 201}}},
    ]
    with python(device) as legacy:
        for message in messages:
            expected = legacy.post('/', json=message, headers=HEADERS)
            actual = post(rust_server, device, message)
            assert (actual.status_code, actual.json()) == (expected.status_code, expected.json()), message
        notice = {'jsonrpc': '2.0', 'method': 'notifications/initialized'}
        assert legacy.post('/', json=notice, headers=HEADERS).status_code == 202
        assert post(rust_server, device, notice).status_code == 202
    assert len(post(rust_server, device, messages[3]).json()['result']['tools']) == 84


def test_bearer_and_transport_checks_precede_any_tool(rust_server):
    owner, _ = account()
    device = pair(owner, ['tasks'])
    backup = pair(owner, ['backup'])
    ping = {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}
    missing = rust_server.post('/mcp/', json=ping, headers=HEADERS)
    assert (missing.status_code, missing.json()['detail']) == (401, 'Geräteschlüssel fehlt.')
    wrong = post(rust_server, {'token': 'x' * 40}, ping)
    assert (wrong.status_code, wrong.json()['detail']) == (401, 'Gerät nicht verbunden oder Zugriff beendet.')
    only = post(rust_server, backup, ping)
    assert (only.status_code, only.json()['detail']) == (403, 'Dieses Gerät ist nur für Sicherungen freigegeben.')
    assert post(rust_server, device, ping, Host='evil.test').status_code == 421
    assert post(rust_server, device, ping, Origin='https://evil.test').status_code == 403
    assert post(rust_server, device, ping, Origin='http://testserver').json()['result'] == {}
    assert post(rust_server, device, ping, Accept='text/event-stream').status_code == 406
    assert post(rust_server, device, ping, **{'MCP-Protocol-Version': '1999-01-01'}).status_code == 400
    bearer = {'Authorization': 'Bearer ' + device['token']}
    typed = rust_server.post('/mcp/', content=json.dumps(ping), headers={**bearer, 'Content-Type': 'text/plain'})
    assert (typed.status_code, typed.text) == (400, 'Invalid Content-Type header')
    assert rust_server.delete('/mcp/', headers=bearer).status_code == 405
    assert rust_server.put('/mcp/', json=ping, headers=bearer).headers['allow'] == 'GET, POST, DELETE'
    assert rust_server.get('/mcp/', headers={**bearer, 'Accept': 'application/json'}).status_code == 406
    assert rust_server.post('/mcp', json=ping, headers=bearer).headers['location'] == '/mcp/'
    assert rust_server.post('/mcp/other', json=ping, headers=bearer).status_code == 404
    assert rust_server.post('/mcp/other', json=ping).status_code == 401


def test_native_tools_share_results_grants_and_receipts_with_python(rust_server):
    owner, _ = account()
    device = pair(owner, ['tasks', 'notifications', 'projects', 'inbox', 'artifacts'])
    status = value(call(rust_server, device, 'lumen_server_status'))
    marker = mcp.caller.set(token_user(device['token']))
    try:
        assert status == json.loads(json.dumps(mcp.lumen_server_status()))
        key = str(uuid4())
        project = value(call(rust_server, device, 'lumen_server_project_create', {'title': 'Atlas', 'idempotency_key': key}))
        assert mcp.lumen_server_project_create('Atlas', key) == project
        listed = value(call(rust_server, device, 'lumen_server_projects', {'offset': '0'}))
        assert listed == mcp.lumen_server_projects() and listed['items'][0]['id'] == project['id']
        preview = {'name': 'Daily', 'source_ids': None}
        native, legacy = value(call(rust_server, device, 'lumen_server_routine_preview', preview)), mcp.lumen_server_routine_preview(**preview)
        assert len(native.pop('next_runs')) == len(legacy.pop('next_runs')) == 3 and native == legacy
        saved = value(call(rust_server, device, 'lumen_inbox_contact_save', {'contact': person()}))
        assert value(call(rust_server, device, 'lumen_inbox_contacts', {'search': 'Mara', 'after': ''})) == mcp.lumen_inbox_contacts('Mara')
        assert blocks(call(rust_server, device, 'lumen_inbox_recipients', {'query': 'Mara'})) == mcp.lumen_inbox_recipients('Mara')
        notice = {'kind': 'result', 'title': 'Done', 'body': 'Synthetic', 'idempotency_key': str(uuid4()).upper()}
        sent = value(call(rust_server, device, 'lumen_notification_send', notice))
        assert value(call(rust_server, device, 'lumen_notification_send', notice)) == sent
        assert value(call(rust_server, device, 'lumen_notifications_list')) == mcp.lumen_notifications_list()
    finally:
        mcp.caller.reset(marker)
    invalid = call(rust_server, device, 'lumen_server_project', {'project_id': 'x', 'offset': 'many'})
    assert invalid['isError'] and invalid['content'][0]['text'].startswith(
        'Error executing tool lumen_server_project: 1 validation error for lumen_server_projectArguments\noffset')
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
    denied = call(rust_server, device, 'lumen_inbox_contacts')
    assert denied == {'content': [{'type': 'text', 'text': 'Error executing tool lumen_inbox_contacts'}], 'isError': True}
    assert saved['name'] not in json.dumps(denied)


def test_native_tasks_retry_cancel_and_stay_private(rust_server):
    owner, _ = account()
    device = pair(owner, ['tasks'])
    outsider = pair(account()[0], ['tasks'])
    request = {'prompt': 'Native MCP task', 'idempotency_key': str(uuid4())}
    task = value(call(rust_server, device, 'lumen_server_submit', request))
    assert value(call(rust_server, device, 'lumen_server_submit', request))['id'] == task['id']
    assert value(call(rust_server, device, 'lumen_server_task', {'task_id': task['id']}))['prompt'] == request['prompt']
    hidden = call(rust_server, outsider, 'lumen_server_task', {'task_id': task['id']})
    assert hidden['isError'] and request['prompt'] not in json.dumps(hidden)
    file = call(rust_server, device, 'lumen_server_submit', {**request, 'idempotency_key': str(uuid4()),
        'references': [{'id': str(uuid4()), 'kind': 'file', 'revision': 1}]})
    assert file['isError']
    assert value(call(rust_server, device, 'lumen_server_cancel', {'task_id': task['id']}))['state'] == 'cancelled'
    translated = value(call(rust_server, device, 'lumen_server_translate',
        {'text': 'Hallo', 'idempotency_key': str(uuid4()), 'language': 'English'}))
    assert translated['kind'] == 'text_transform'


def test_native_inbox_reads_match_python_and_recheck_the_grant(request, monkeypatch, tmp_path):
    from test_rust_inbox_messages import seed
    owner, _, cfg, native, rows = seed(request, monkeypatch, tmp_path)
    device = pair(owner, ['inbox'])
    identity = str(rows[0]['reference_id'])
    marker = mcp.caller.set(token_user(device['token']))
    try:
        accounts = blocks(call(native, device, 'lumen_inbox_accounts'))
        assert accounts == json.loads(json.dumps(mcp.lumen_inbox_accounts(), default=str)) and accounts[0]['id'] == cfg['id']
        organized = value(call(native, device, 'lumen_inbox_organize', {'message_id': identity,
            'changes': {'revision': rows[0]['reference_revision'], 'labels': ['Native']}}))
        assert organized['labels'] == ['Native']
        for selected in ('', cfg['id']):
            labels = value(call(native, device, 'lumen_inbox_labels', {'account_id': selected}))
            assert labels == mcp.lumen_inbox_labels(selected or None) and labels['items'] == [{'name': 'Native', 'count': 1}]
        thread = value(call(native, device, 'lumen_inbox_thread', {'message_id': identity}))
        assert thread == json.loads(json.dumps(mcp.lumen_inbox_thread(identity), default=str))
    finally:
        mcp.caller.reset(marker)
    other = pair(account()[0], ['inbox'])
    assert call(native, other, 'lumen_inbox_thread', {'message_id': identity})['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
    assert call(native, device, 'lumen_inbox_labels')['isError']


def test_native_mail_reads_and_tool_discovery_follow_the_device_grants(imap_server, rust_server, monkeypatch, tmp_path):
    from test_rust_mail_body import mixed
    from test_rust_mail_folders import mailbox
    mixed(imap_server)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = rust_server
    device = pair(owner, ['inbox', 'tasks'])
    web = '/api/inbox/accounts/' + cfg['id']
    # The paired tools return what the signed-in Inbox reads.
    folders = value(call(native, device, 'lumen_inbox_folders', {'account_id': cfg['id']}))
    assert folders == owner.get(web + '/folders').json() and folders
    listed = value(call(native, device, 'lumen_inbox_messages', {'account_id': cfg['id']}))
    assert listed == owner.get(web + '/messages').json() and listed['messages'][0]['subject'] == 'MIME sample'
    assert call(native, device, 'lumen_inbox_messages', {'account_id': cfg['id'], 'before': 1})['isError']
    one = value(call(native, device, 'lumen_inbox_message', {'account_id': cfg['id'], 'uid': 1, 'validity': 7}))
    assert one == owner.get(web + '/messages/1', params={'validity': 7}).json() and 'Grüsse' in json.dumps(one, ensure_ascii=False)
    assert call(native, device, 'lumen_inbox_message', {'account_id': cfg['id'], 'uid': 1, 'validity': 0})['isError']
    assert not {b'STORE', b'APPEND', b'EXPUNGE'} & set(imap_server['verbs'])
    accounts = value(call(native, device, 'lumen_inbox_read', {'area': 'accounts'}))
    assert cfg['id'] in json.dumps(accounts)
    assert not call(native, device, 'lumen_inbox_organized', {'view': 'favorites'})['isError']
    assert not call(native, device, 'lumen_inbox_search', {'account_id': cfg['id'], 'filters': {}})['isError']
    # Discovery: a compact overview first, full schemas for at most eight exact names.
    overview = blocks(call(native, device, 'lumen_server_tools'))
    names = {row['name'] for row in overview}
    assert 'lumen_inbox_read' in names and all(set(row) == {'name', 'description', 'writes'} for row in overview)
    assert 'lumen_conversation_read' not in names and 'lumen_notes_read' not in names, 'No memory capability on this device'
    [detailed] = blocks(call(native, device, 'lumen_server_tools', {'names': ['lumen_inbox_read', 'lumen_notes_read']}))
    assert detailed['name'] == 'lumen_inbox_read' and detailed['inputSchema']['properties']['area']
    assert call(native, device, 'lumen_server_tools', {'names': ['x'] * 9})['isError']
    read = value(call(native, device, 'lumen_server_read', {'name': 'lumen_inbox_read', 'arguments': {'area': 'accounts'}}))
    assert read == {'result': accounts}
    writing = next(row['name'] for row in overview if row['writes'])
    assert call(native, device, 'lumen_server_read', {'name': writing, 'arguments': {}})['isError']
    assert call(native, device, 'lumen_server_read', {'name': 'lumen_notes_read', 'arguments': {}})['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
    assert call(native, device, 'lumen_inbox_folders', {'account_id': cfg['id']})['isError']
    assert call(native, device, 'lumen_inbox_read', {'area': 'accounts'})['isError']
    assert 'lumen_inbox_read' not in {row['name'] for row in blocks(call(native, device, 'lumen_server_tools'))}
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['inbox']}).raise_for_status()
    assert call(native, device, 'lumen_server_tools')['isError']


def test_native_change_proposal_matches_python_for_own_and_foreign_tasks(rust_server):
    owner, _ = account()
    device = pair(owner, ['tasks'])
    outsider = pair(account()[0], ['tasks'])
    tasks = [value(call(rust_server, device, 'lumen_server_submit', {'prompt': 'Remember', 'idempotency_key': str(uuid4())}))
             for _ in range(2)]
    change = {'title': 'Lieblingsfarbe', 'body': 'Blau'}
    native = call(rust_server, device, 'lumen_server_propose_change', {'task_id': tasks[0]['id'], **change})
    marker, bearer = mcp.caller.set(token_user(device['token'])), mcp._bearer.set(device['token'])
    try:
        try:
            legacy = json.loads(json.dumps(mcp.lumen_server_propose_change(tasks[1]['id'], **change)))
        except Exception:
            legacy = None
    finally:
        mcp.caller.reset(marker)
        mcp._bearer.reset(bearer)
    if legacy is None:
        assert native['isError']
    else:
        proposal = value(native)
        assert set(proposal) == set(legacy) and proposal['task_id'] == tasks[0]['id']
        varying = {'id', 'task_id', 'created', 'expires', 'updated'}
        assert {k: v for k, v in proposal.items() if k not in varying} == {k: v for k, v in legacy.items() if k not in varying}
    assert call(rust_server, outsider, 'lumen_server_propose_change', {'task_id': tasks[0]['id'], **change})['isError']


def test_native_household_tools_keep_grants_revisions_and_receipt_rights(rust_server):
    owner, _ = account()
    device = pair(owner, ['household'])
    entry = {'id': str(uuid4()), 'revision': 0, 'title': 'Strom', 'due': '2026-12-31', 'remind_days': '14'}
    saved = value(call(rust_server, device, 'lumen_household_save', {'entry': json.dumps(entry)}))
    assert (saved['revision'], saved['due'], saved['can_write']) == (1, '2026-12-31', True)
    assert value(call(rust_server, device, 'lumen_household_save', {'entry': entry}))['revision'] == 1
    assert call(rust_server, device, 'lumen_household_save', {'entry': {**entry, 'title': 'Stale'}})['isError']
    assert call(rust_server, device, 'lumen_household_save', {'entry': {**entry, 'data_owner': 'x'}})['isError']
    archived = value(call(rust_server, device, 'lumen_household_save', {'entry': {**saved, 'archived': True}}))
    assert blocks(call(rust_server, device, 'lumen_household_entries')) == []
    [listed] = blocks(call(rust_server, device, 'lumen_household_entries', {'archived': 'true'}))
    assert listed['id'] == entry['id'] and listed['revision'] == 2 and listed['linked_files'] == []
    assert call(rust_server, device, 'lumen_household_entries', {'offset': 1000001})['isError']
    marker = mcp.caller.set(token_user(device['token']))
    try:
        assert mcp.lumen_household_entries(True) == [listed]
        # Linked receipts additionally need the artifacts grant, as before.
        file_id = owner.post('/api/files', files={'file': ('bill.txt', b'Bill')}).json()['id']
        receipt = {**archived, 'archived': False, 'file_ids': [file_id]}
        assert call(rust_server, device, 'lumen_household_save', {'entry': receipt})['isError']
        owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['household', 'artifacts']}).raise_for_status()
        assert mcp.lumen_household_save(receipt)['file_ids'] == [file_id]
    finally:
        mcp.caller.reset(marker)
    other = pair(account()[0], ['household'])
    assert blocks(call(rust_server, other, 'lumen_household_entries', {'archived': True})) == []
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
    assert call(rust_server, device, 'lumen_household_entries')['isError']


def test_native_desktop_requests_and_sync_match_python(rust_server):
    """devices2: launch, snapshot, request status and sync use the one native device owner."""
    owner, _ = account()
    device = pair(owner, ['tasks', 'desktop', 'system_read', 'memory', 'notifications'])
    other = pair(owner, ['tasks', 'desktop'])
    marker, bearer = mcp.caller.set(token_user(device['token'])), mcp._bearer.set(device['token'])
    try:
        assert value(call(rust_server, device, 'lumen_server_sync')) == mcp.lumen_server_sync()
        opened = value(call(rust_server, device, 'lumen_desktop_open_app', {'app': 'system'}))
        assert (opened['app'], opened['device_id'], opened['state']) == ('system', device['id'], 'pending')
        snapshot = mcp.lumen_desktop_system_status()
        assert snapshot['app'] == 'system_snapshot' and snapshot['device_id'] == device['id']
        native = value(call(rust_server, device, 'lumen_desktop_request_status', {'request_id': snapshot['id']}))
        assert native == mcp.lumen_desktop_request_status(snapshot['id'])
        assert call(rust_server, device, 'lumen_desktop_open_app', {'app': 'terminal'})['isError']
    finally:
        mcp.caller.reset(marker)
        mcp._bearer.reset(bearer)
    foreign = call(rust_server, other, 'lumen_desktop_request_status', {'request_id': snapshot['id']})
    assert foreign['isError'] and snapshot['id'] not in json.dumps(foreign)
    assert call(rust_server, other, 'lumen_desktop_system_status')['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
    assert call(rust_server, device, 'lumen_desktop_open_app', {'app': 'system'})['isError']


def test_native_media_tools_keep_request_ids_and_grants(rust_server):
    from test_speech import wav

    owner, _ = account()
    device = pair(owner, ['tasks'])
    args = {'request_id': 'radio-1', 'mode': 'radio', 'text': 'Synthetic selected text'}
    task = value(call(rust_server, device, 'lumen_media_script', args))
    assert task['kind'] == 'radio_script' and 'data_owner' not in task
    assert value(call(rust_server, device, 'lumen_media_script', args))['id'] == task['id']
    assert call(rust_server, device, 'lumen_media_script', {**args, 'minutes': 21})['isError']
    # The library and file sources need the artifacts grant, as before.
    file = owner.post('/api/files', files={'file': ('recording.wav', wav(), 'audio/wav')}).json()
    ref = {'id': file['id'], 'kind': 'file', 'revision': file['version'], 'mode': 'reference'}
    chosen = {'request_id': 'radio-2', 'mode': 'radio', 'attachments': [ref]}
    assert call(rust_server, device, 'lumen_media_library')['isError']
    assert call(rust_server, device, 'lumen_media_script', chosen)['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks', 'artifacts']}).raise_for_status()
    [listed] = blocks(call(rust_server, device, 'lumen_media_library'))
    assert listed['id'] == file['id'] and 'area' not in listed
    other = pair(account()[0], ['tasks', 'artifacts'])
    assert blocks(call(rust_server, other, 'lumen_media_library')) == []
    assert call(rust_server, other, 'lumen_media_script', chosen)['isError']


def test_native_code_tools_share_discovery_drafts_test_and_control(rust_server):
    from test_code_block_v3 import node, plan
    from server.db import connection

    owner, user = account()
    device = pair(owner, ['tasks', 'notes'])
    run = lambda name, **args: call(rust_server, device, 'lumen_server_code_' + name, args)
    assert value(run('list'))['capabilities']['version'] == 3
    flow = json.dumps(plan({'kind': 'text', 'text': 'Only a test'}, node('save_note', 'Paired note')))
    request = str(uuid4())
    item = value(run('prepare', title='Paired draft', plan=flow, request_id=request))
    assert value(run('prepare', title='Paired draft', plan=flow, request_id=request))['id'] == item['id']
    assert value(run('read', entry_id=item['id']))['url'] == '/?app=code&entry=' + item['id']
    assert value(run('preview', entry_id=item['id'], revision=item['revision']))['writes'] is False
    started = value(run('start', entry_id=item['id'], revision=item['revision'], request_id=str(uuid4())))
    control = lambda revision, action: run('control', entry_id=item['id'], run_id=started['id'], revision=revision, action=action)
    paused = value(control(started['revision'], 'pause'))
    assert paused['state'] == 'paused'
    assert control(paused['revision'], 'approve')['isError']
    assert value(control(paused['revision'], 'cancel'))['state'] == 'cancelled'
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Paired note'").fetchone()
    assert run('read', entry_id=item['id'])['isError'] is False
    stranger = pair(account()[0], ['tasks'])
    assert call(rust_server, stranger, 'lumen_server_code_read', {'entry_id': item['id']})['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['notes']}).raise_for_status()
    assert run('list')['isError']
