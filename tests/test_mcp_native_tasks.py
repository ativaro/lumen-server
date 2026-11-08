"""Real paired MCP requests use native task handlers and current bearer authority."""
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


@pytest.fixture(autouse=True)
def protocol_transport(isolated_database, monkeypatch):
    from importlib import import_module
    from mcp.server.transport_security import TransportSecuritySettings
    from server import mcp

    transport = mcp.server.streamable_http_app(streamable_http_path="/", stateless_http=True,
        json_response=True, transport_security=TransportSecuritySettings(allowed_hosts=["testserver"], allowed_origins=[]))
    monkeypatch.setattr(mcp, "transport", transport)
    monkeypatch.setattr(import_module("server.app"), "transport", transport)


def rpc(client, name, arguments):
    response = client.post('/mcp/', json={'jsonrpc': '2.0', 'id': 1,
        'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})
    assert response.status_code == 200, response.text
    result = response.json()['result']
    assert not result.get('isError'), result
    return result.get('structuredContent') or json.loads(result['content'][0]['text'])


def pair(owner):
    result = owner.post('/api/devices', json={'name': 'MCP qualification',
        'capabilities': ['tasks', 'desktop', 'artifacts']})
    assert result.status_code == 200, result.text
    return result.json()


def client(pair):
    return TestClient(app, headers={'Authorization': 'Bearer ' + pair['token'],
        'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18'})


def test_paired_mcp_native_submit_read_list_retry_cancel_and_revoke(isolated_database, monkeypatch):
    owner, user = account()
    device = pair(owner)
    other, _ = account()
    outsider = pair(other)
    from server import mcp
    def legacy(*args, **kwargs):
        raise AssertionError('Legacy task implementation was called')
    monkeypatch.setattr(mcp, 'task', legacy)
    request = {'prompt': 'MCP native task', 'idempotency_key': str(uuid4())}
    with client(device) as native:
        task = rpc(native, 'lumen_server_submit', request)
        assert rpc(native, 'lumen_server_submit', request)['id'] == task['id']
        assert rpc(native, 'lumen_server_task', {'task_id': task['id']})['prompt'] == request['prompt']
        listed = rpc(native, 'lumen_server_read', {'name': 'lumen_tasks_list'})
        assert [r['id'] for r in listed['result']] == [task['id']]
        assert rpc(native, 'lumen_server_cancel', {'task_id': task['id']})['state'] == 'cancelled'
        owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': []}).raise_for_status()
        denied = native.post('/mcp/', json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'lumen_server_task', 'arguments': {'task_id': task['id']}}})
        assert denied.status_code == 403
        native.headers['Authorization'] = 'Bearer ' + outsider['token']
        result = native.post('/mcp/', json={'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
            'params': {'name': 'lumen_server_task', 'arguments': {'task_id': task['id']}}})
        assert result.status_code == 200 and result.json()['result']['isError']
        assert request['prompt'] not in result.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == 1


def test_paired_mcp_native_completion_fences_and_replay(isolated_database):
    owner, _ = account()
    device = pair(owner)
    with client(device) as native:
        task = rpc(native, 'lumen_server_submit', {'prompt': 'Local result test', 'idempotency_key': str(uuid4())})
        owner.post('/api/tasks/' + task['id'] + '/pause').raise_for_status()
        task = rpc(native, 'lumen_server_task', {'task_id': task['id']})
        moved = owner.post('/api/tasks/' + task['id'] + '/handoff', json={
            'revision': task['revision'], 'target': device['id'], 'checkpoint': 'Ready for local work',
            'idempotency_key': str(uuid4())})
        assert moved.status_code == 200, moved.text
        current = rpc(native, 'lumen_server_task', {'task_id': task['id']})
        claimed = native.post('/bridge/tasks/' + task['id'] + '/claim', json={
            'revision': current['revision'], 'generation': current['generation']})
        assert claimed.status_code == 200, claimed.text
        current = rpc(native, 'lumen_server_task', {'task_id': task['id']})
        request = {'task_id': task['id'], 'revision': current['revision'],
            'generation': current['generation'], 'result': 'Synthetic verified result'}
        assert rpc(native, 'lumen_server_complete', request)['ok']
        assert rpc(native, 'lumen_server_complete', request)['replayed']
        assert rpc(native, 'lumen_server_task', {'task_id': task['id']})['result'] == request['result']
        request['result'] = 'Different result'
        denied = native.post('/mcp/', json={'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
            'params': {'name': 'lumen_server_complete', 'arguments': request}})
        assert denied.status_code == 200 and denied.json()['result']['isError']


def test_paired_mcp_open_artifact_is_only_a_bounded_local_request(isolated_database):
    owner, user = account()
    device = pair(owner)
    file = owner.post('/api/files', files={'file': ('example.txt', b'Ordinary file', 'text/plain')}).json()
    with client(device) as native:
        for _ in range(5):
            action = rpc(native, 'lumen_server_open_artifact', {'file_id': file['id']})
            assert action['state'] == 'pending' and action['device_id'] == device['id']
        full = native.post('/mcp/', json={'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
            'params': {'name': 'lumen_server_open_artifact', 'arguments': {'file_id': file['id']}}})
        assert full.status_code == 200 and full.json()['result']['isError']
        owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['tasks']}).raise_for_status()
        denied = native.post('/mcp/', json={'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call',
            'params': {'name': 'lumen_server_open_artifact', 'arguments': {'file_id': file['id']}}})
        assert denied.status_code == 200 and denied.json()['result']['isError']
    with connection() as db:
        rows = db.execute('SELECT state FROM desktop_actions WHERE device_id=%s', (device['id'],)).fetchall()
    assert len(rows) == 5 and all(r['state'] == 'pending' for r in rows)
