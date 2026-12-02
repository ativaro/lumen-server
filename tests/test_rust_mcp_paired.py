"""The native paired MCP endpoint keeps the catalogue, wire format, grants and results."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from database import connection
from rust_tool_fixture import drive_tools as drive_tools
import paired_mcp as mcp
from paired_mcp import token_user, unwatched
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


def refused(result):
    """What the endpoint answers a call that would change something at once: nobody watches this access, and the way out is told."""
    assert result['isError'] is True, result
    [block] = result['content']
    assert block['text'].startswith('Error executing tool lumen_') and 'Gerätezugang' in block['text'] and 'lumen_server_submit' in block['text'], block


def test_catalogue_and_protocol_keep_the_recorded_wire_answers(rust_server):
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
    # The wire answers equalled the retired Python server's at a7b0ce21; they are kept as recorded.
    golden = Path(__file__).with_name('fixtures') / 'mcp_paired_protocol.json'
    actual = [[reply.status_code, reply.json()] for reply in (post(rust_server, device, m) for m in messages)]
    if os.getenv('LUMEN_RECORD_GOLDEN') == '1':
        golden.write_text(json.dumps(actual, indent=1, ensure_ascii=False, sort_keys=True) + '\n')
    assert actual == json.loads(golden.read_text())
    assert post(rust_server, device, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}).status_code == 202
    assert len(post(rust_server, device, messages[3]).json()['result']['tools']) == 83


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
        refused(call(rust_server, device, 'lumen_server_project_create', {'title': 'Atlas', 'idempotency_key': key}))
        unwatched(mcp.lumen_server_project_create, 'Atlas', key)
        project = owner.post('/api/project-collections', json={'id': key, 'title': 'Atlas'}).json()
        listed = value(call(rust_server, device, 'lumen_server_projects', {'offset': '0'}))
        assert listed == mcp.lumen_server_projects() and listed['items'][0]['id'] == project['id']
        preview = {'name': 'Daily', 'source_ids': None}
        native, legacy = value(call(rust_server, device, 'lumen_server_routine_preview', preview)), mcp.lumen_server_routine_preview(**preview)
        assert len(native.pop('next_runs')) == len(legacy.pop('next_runs')) == 3 and native == legacy
        refused(call(rust_server, device, 'lumen_inbox_contact_save', {'contact': person()}))
        saved = owner.post('/api/inbox/contacts', json=person()).json()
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


@pytest.mark.parametrize("program", [False, True], ids=["device", "program"])
def test_native_inbox_reads_match_python_and_recheck_the_grant(request, monkeypatch, tmp_path, program):
    from test_rust_inbox_messages import seed
    from rust_tool_fixture import invoke, running
    owner, user, cfg, native, rows = seed(request, monkeypatch, tmp_path)
    from test_desktop_seat import keyed_device
    device = keyed_device(owner, capabilities=['inbox'])
    original = device["token"]
    if program:
        response = native.post("/api/auth/desktop/program-access", headers={"Authorization": "Bearer " + device["seat_token"]})
        assert response.status_code == 200
        device["token"] = response.json()["program_token"]
    identity = str(rows[0]['reference_id'])
    marker = mcp.caller.set(token_user(original))
    try:
        accounts = blocks(call(native, device, 'lumen_inbox_accounts'))
        assert accounts == json.loads(json.dumps(mcp.lumen_inbox_accounts(), default=str)) and accounts[0]['id'] == cfg['id']
        changes = {'revision': rows[0]['reference_revision'], 'labels': ['Native']}
        # Nobody watches this access: sorting mail is refused here, and a conversation she watches does it.
        refused(call(native, device, 'lumen_inbox_organize', {'message_id': identity, 'changes': changes}))
        assert call(native, device, 'lumen_inbox_labels')['isError'] is False and value(call(native, device, 'lumen_inbox_labels'))['items'] == []
        organized = invoke(running(owner, user), 'lumen_inbox_organize', {'message_id': identity, 'changes': changes})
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


@pytest.mark.parametrize("program", [False, True], ids=["device", "program"])
def test_native_mail_reads_and_tool_discovery_follow_the_device_grants(imap_server, rust_server, monkeypatch, tmp_path, program):
    from test_rust_mail_body import mixed
    from test_rust_mail_folders import mailbox
    mixed(imap_server)
    owner, _, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = rust_server
    from test_desktop_seat import keyed_device
    device = keyed_device(owner, capabilities=['inbox', 'tasks'])
    if program:
        response = native.post("/api/auth/desktop/program-access", headers={"Authorization": "Bearer " + device["seat_token"]})
        assert response.status_code == 200
        device["token"] = response.json()["program_token"]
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


def test_native_household_tools_read_with_the_grant_and_change_nothing(rust_server):
    owner, _ = account()
    device = pair(owner, ['household'])
    entry = {'id': str(uuid4()), 'revision': 0, 'title': 'Strom', 'due': '2026-12-31', 'remind_days': '14'}
    # Nobody watches this access: saving is refused with the way out, whatever the entry (the web route saves it).
    refused(call(rust_server, device, 'lumen_household_save', {'entry': json.dumps(entry)}))
    refused(call(rust_server, device, 'lumen_household_save', {'entry': entry}))
    assert blocks(call(rust_server, device, 'lumen_household_entries', {'archived': 'true'})) == []
    saved = owner.put('/api/household/' + entry['id'], json={'id': entry['id'], 'title': 'Strom', 'due': '2026-12-31'}).json()
    assert (saved['revision'], saved['due']) == (1, '2026-12-31')
    archived = owner.put('/api/household/' + entry['id'], json={**saved, 'archived': True}).json()
    assert blocks(call(rust_server, device, 'lumen_household_entries')) == []
    [listed] = blocks(call(rust_server, device, 'lumen_household_entries', {'archived': 'true'}))
    assert listed['id'] == entry['id'] and listed['revision'] == 2 and listed['linked_files'] == []
    assert call(rust_server, device, 'lumen_household_entries', {'offset': 1000001})['isError']
    marker = mcp.caller.set(token_user(device['token']))
    try:
        assert mcp.lumen_household_entries(True) == [listed]
        unwatched(mcp.lumen_household_save, {**archived, 'archived': False})
    finally:
        mcp.caller.reset(marker)
    assert owner.get('/api/household', params={'archived': True}).json()[0]['revision'] == 2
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


def test_native_media_tools_read_with_the_grants_and_queue_nothing(rust_server):
    from test_speech import wav

    owner, _ = account()
    device = pair(owner, ['tasks'])
    args = {'request_id': 'radio-1', 'mode': 'radio', 'text': 'Synthetic selected text'}
    # Nobody watches this access: a script is a job with a file of hers as its result, and it is refused (as `lumen_media_*` in a run
    # nobody watches); the way to it is a task of the server (`lumen_server_submit`) or a conversation there.
    refused(call(rust_server, device, 'lumen_media_script', args))
    refused(call(rust_server, device, 'lumen_speak', {'request_id': 'speak-1', 'text': 'Hallo', 'language': 'de'}))
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE kind='radio_script'").fetchone()['n'] == 0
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
    refused(call(rust_server, device, 'lumen_media_script', chosen))
    other = pair(account()[0], ['tasks', 'artifacts'])
    assert blocks(call(rust_server, other, 'lumen_media_library')) == []
    assert call(rust_server, other, 'lumen_media_script', chosen)['isError']


def test_native_code_tools_share_discovery_drafts_and_leave_starting_to_the_person(rust_server):
    from code_plans import node, plan

    owner, user = account()
    device = pair(owner, ['tasks', 'notes'])
    run = lambda name, **args: call(rust_server, device, 'lumen_server_code_' + name, args)
    assert value(run('list'))['capabilities']['version'] == 3
    flow = json.dumps(plan({'kind': 'text', 'text': 'Only a test'}, node('save_note', 'Paired note')))
    request = str(uuid4())
    # A draft is a preparation: it is saved paused and waits for her, so it stays here.
    item = value(run('prepare', title='Paired draft', plan=flow, request_id=request))
    assert value(run('prepare', title='Paired draft', plan=flow, request_id=request))['id'] == item['id']
    assert value(run('read', entry_id=item['id']))['url'] == '/?app=code&entry=' + item['id']
    assert value(run('preview', entry_id=item['id'], revision=item['revision']))['writes'] is False
    # Starting, steering and activating it run what it does: nobody watches this access, so they are refused.
    refused(run('start', entry_id=item['id'], revision=item['revision'], request_id=str(uuid4())))
    refused(run('control', entry_id=item['id'], run_id=str(uuid4()), revision=1, action='pause'))
    refused(run('activation', entry_id=item['id'], revision=item['revision'], trigger_revision=1, enabled=True))
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Paired note'").fetchone()
        assert db.execute("SELECT count(*) n FROM code_block_runs WHERE entry_id=%s", (item['id'],)).fetchone()['n'] == 0
    assert run('read', entry_id=item['id'])['isError'] is False
    stranger = pair(account()[0], ['tasks'])
    assert call(rust_server, stranger, 'lumen_server_code_read', {'entry_id': item['id']})['isError']
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['notes']}).raise_for_status()
    assert run('list')['isError']
