"""Explicit private Linux lost-ACK successor; never collected or run automatically."""
import hashlib
import json
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs
from uuid import UUID, uuid4

MAX_BYTES = 65536


def digest(data):
    return hashlib.sha256(data).hexdigest()


def state(root):
    raw = (root / 'sync-auto.json').read_bytes()
    assert len(raw) <= MAX_BYTES
    return json.loads(raw)


def summary(value):
    result = {key: value[key] for key in ('enabled', 'reason', 'head', 'hash') if key in value}
    if 'pending' in value:
        result['pending'] = {key: value['pending'][key] for key in ('id', 'hash', 'expected')}
    return result


class LostAckApp:
    def __init__(self, audited):
        self.audited, self.armed, self.receipt = audited, None, None
        self.catalogues = []

    async def complete(self, scope, receive):
        messages, body, header_bytes = [], bytearray(), 0

        async def collect(message):
            nonlocal header_bytes
            assert len(messages) < 16
            if message['type'] == 'http.response.start':
                assert not messages
                assert len(message.get('headers', [])) <= 32
                header_bytes = sum(len(k) + len(v) for k, v in message.get('headers', []))
                assert header_bytes <= 4096
            else:
                assert message['type'] == 'http.response.body' and messages
                assert messages[-1]['type'] != 'http.response.body' or messages[-1].get('more_body', False)
                body.extend(message.get('body', b''))
                assert len(body) <= MAX_BYTES
            messages.append(message)

        await self.audited(scope, receive, collect)
        return messages, body

    async def __call__(self, scope, receive, send):
        if scope['method'] == 'GET' and scope['path'] == '/bridge/vault' and self.receipt is not None:
            messages, body = await self.complete(scope, receive)
            assert messages[0]['status'] == 200 and not messages[-1].get('more_body', False)
            rows = json.loads(body)
            assert isinstance(rows, list) and len(rows) <= 3 and len(self.catalogues) < 40
            self.catalogues.append(dict(body_bytes=len(body), body_sha256=digest(body),
                                       rows=[{key: row[key] for key in ('id', 'parent', 'current', 'sha256', 'size')} for row in rows]))
            for message in messages:
                await send(message)
            return
        if self.armed is None or scope['method'] != 'POST':
            return await self.audited(scope, receive, send)
        root, expected, checksum = self.armed
        self.armed = None
        identity = str(UUID(scope['path'].removeprefix('/bridge/vault/')))
        assert parse_qs(scope['query_string'].decode('ascii'), strict_parsing=True) == {'expected': [expected]}
        before = state(root)
        assert before['enabled'] is True and before['reason'] == 'checking'
        assert before['pending'] == dict(id=identity, hash=checksum, expected=expected)
        messages, body = await self.complete(scope, receive)
        assert messages[0]['type'] == 'http.response.start' and messages[0]['status'] == 200
        assert messages[-1]['type'] == 'http.response.body' and not messages[-1].get('more_body', False)
        actual = json.loads(body)
        assert actual['applied'] is True
        for row in (actual['version'], actual['head']):
            assert row['id'] == identity and row['parent'] == expected and row['sha256'] == checksum
            assert row['current'] is True and row['size'] == self.audited.records[-1]['input_bytes']
        assert self.audited.records[-1]['input_sha256'] == checksum
        from server.db import connection
        # A fresh connection must see the commit before any downstream response byte.
        with connection() as db:
            rows = db.execute('SELECT id,parent,current,sha256,size FROM vault_versions').fetchall()
        committed = next(row for row in rows if str(row['id']) == identity)
        assert len(rows) == 2 and [str(row['id']) for row in rows if row['current']] == [identity]
        assert str(committed['parent']) == expected and committed['sha256'] == checksum
        assert committed['size'] == actual['version']['size']
        headers = messages[0].get('headers', [])
        assert not any(key.lower() == b'transfer-encoding' for key, _ in headers)
        self.receipt = dict(id=identity, parent=expected, sha256=checksum, size=committed['size'],
                            upstream_status=200, upstream_body_bytes=len(body), upstream_body_sha256=digest(body),
                            upstream_complete=True, commit_visible_before_abort=True, current=True,
                            pending_before_post=summary(before), downstream_body_bytes=len(body),
                            downstream_body_sha256=digest(body), final_chunk_sent=False)
        await send(dict(type='http.response.start', status=messages[0]['status'],
                        headers=[(k, v) for k, v in headers if k.lower() != b'content-length']))
        await send(dict(type='http.response.body', body=bytes(body), more_body=True))
        raise RuntimeError('Owned validation chunk terminator withheld')


def run(*, roots, envs, broker, audited, loss, expected, identity, d0, diagnostics, master, scope):
    root = roots[0]
    native_records = diagnostics['native']

    def native(operation, incomplete=False, **args):
        assert len(native_records) < 40
        payload = json.dumps(dict(root=str(root), op=operation, **args)).encode()
        assert len(payload) <= MAX_BYTES
        record = dict(operation=operation, peer=0)
        native_records.append(record)
        def limits():
            resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES, MAX_BYTES))
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            child = subprocess.Popen([sys.executable, '-B', '/qualification/desktop/vault_sync.py'],
                                     stdin=subprocess.PIPE, stdout=output, stderr=errors,
                                     env=envs[0], preexec_fn=limits)
            try:
                child.communicate(payload, timeout=20)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)
                record['child_returncode'] = child.returncode
                raise AssertionError('bounded child timeout') from None
            output.seek(0)
            errors.seek(0)
            raw, error = output.read(MAX_BYTES + 1), errors.read(MAX_BYTES + 1)
        classification = ('empty' if not error else 'IncompleteRead' if len(error) <= 128 and
                          re.fullmatch(rb'IncompleteRead\([0-9]{1,5} bytes read(?:, [0-9]{1,5} more expected)?\)\n?', error) else 'other')
        record.update(child_returncode=child.returncode,
                      stdout_bytes=len(raw), stdout_sha256=digest(raw), stderr_bytes=len(error),
                      stderr_sha256=digest(error), error_class=classification)
        assert len(raw) <= MAX_BYTES and len(error) <= MAX_BYTES
        if incomplete:
            assert child.returncode == 1 and not raw and classification == 'IncompleteRead'
            return
        assert child.returncode == 0 and not error
        value = json.loads(raw)
        record['safe_response'] = {key: value[key] for key in ('enabled', 'reason', 'last_sync', 'sha256') if key in value}
        return value

    def save(value):
        # Labelled local-state negatives only, never fabricate a positive pending receipt.
        (root / 'sync-auto.json').write_text(json.dumps(value))
        assert (root / 'sync-auto.json').stat().st_mode & 0o077 == 0

    def posts():
        return [row for row in audited.records if row['method'] == 'POST']

    info = state(root) if (root / 'sync-auto.json').exists() else None
    assert info is None
    # The real helper checks local ciphertext equals current D0 before enabling.
    assert native('auto-enable', scope=scope)['reason'] == 'ready'
    changed = dict(expected, Notes='Lumen owned lost ACK')
    broker(root, [['open', master], ['put', identity, *[v for item in changed.items() for v in item]]])
    checksum = digest((root / 'vault.kdbx').read_bytes())
    loss.armed = (root, d0, checksum)
    post_before = len(posts())
    native('auto-poll', incomplete=True)
    pending = state(root)
    assert summary(pending) == loss.receipt['pending_before_post']
    assert pending['enabled'] is True and pending['reason'] == 'checking'
    assert digest((root / 'vault.kdbx').read_bytes()) == checksum
    assert len(posts()) == post_before + 1
    assert posts()[-1]['path'] == '/bridge/vault/' + pending['pending']['id']
    assert posts()[-1]['input_sha256'] == pending['pending']['hash'] == checksum
    before_resolution = len(audited.records)
    assert native('auto-poll')['reason'] == 'published'
    assert any(row['id'] == loss.receipt['id'] and row['sha256'] == checksum and row['parent'] == d0 and row['current'] is True
               for row in loss.catalogues[-1]['rows'])
    resolved = state(root)
    assert resolved['enabled'] is True and 'pending' not in resolved
    assert resolved['head'] == loss.receipt['id'] and resolved['hash'] == checksum
    assert [row['path'] for row in audited.records[before_resolution:]] == ['/bridge/me', '/bridge/vault']
    assert native('auto-status')['reason'] == 'published'
    assert native('auto-poll')['reason'] == 'published' and len(posts()) == post_before + 1
    incoming = native('download', scope=scope, id=resolved['head'], sha256=checksum)
    assert digest(Path(incoming['path']).read_bytes()) == checksum
    # Open the exact committed download in peer B without overwriting its fields.
    local_b = digest((roots[1] / 'vault.kdbx').read_bytes())
    broker(roots[1], [['open', master], ['adopt-sync', incoming['path'], checksum, local_b]])
    row = broker(roots[1], [['open', master], ['list']])[1]
    assert len(row) == 6 and row[0] == identity
    values = broker(roots[1], [['open', master], *[['get', identity, key] for key in changed]])[1:]
    assert {key: value[0] for key, value in zip(changed, values)} == changed
    negatives = []
    for kind in ('missing-uuid', 'wrong-hash', 'wrong-parent'):
        candidate = json.loads(json.dumps(pending))
        candidate['pending'].update({'missing-uuid': dict(id=str(uuid4())),
                                     'wrong-hash': dict(hash='0' * 64),
                                     'wrong-parent': dict(expected=str(uuid4()))}[kind])
        save(candidate)
        count = len(audited.records)
        answer = native('auto-poll')
        paused = state(root)
        assert answer['enabled'] is False and answer['reason'] == 'uncertain'
        assert paused['pending'] == candidate['pending'] and paused['enabled'] is False
        assert [row['path'] for row in audited.records[count:]] == ['/bridge/me', '/bridge/vault']
        after_get = len(audited.records)
        assert native('auto-poll')['reason'] == 'uncertain' and len(audited.records) == after_get
        assert len(posts()) == post_before + 1
        negatives.append(dict(kind=kind, state=summary(paused), http_count=after_get - count, post_count=0))
    save(resolved)
    from server.db import connection
    with connection() as db:
        rows = db.execute('SELECT id,parent,current,sha256,size FROM vault_versions').fetchall()
    assert len(rows) == 2 and {str(row['id']) for row in rows} == {d0, resolved['head']}
    assert [str(row['id']) for row in rows if row['current']] == [resolved['head']]
    committed = next(row for row in rows if str(row['id']) == resolved['head'])
    assert str(committed['parent']) == d0 and committed['sha256'] == checksum and committed['size'] == loss.receipt['size']
    assert digest((root / 'vault.kdbx').read_bytes()) == checksum
    assert len(posts()) == 2 and sum(row['path'] == '/bridge/vault/' + resolved['head'] for row in posts()) == 1
    assert len(audited.records) == 25
    return dict(status='PASS_LOST_ACK_LINUX_ONLY', requests=audited.records, native=native_records,
                lost_ack_receipt=loss.receipt, actual_catalogues=loss.catalogues, resolved_state=summary(resolved), negative_controls=negatives,
                database_rows=[dict(id=str(row['id']), parent=str(row['parent']) if row['parent'] else None,
                                    current=row['current'], sha256=row['sha256'], size=row['size']) for row in rows],
                version_count=2, post_count=len(posts()), target_post_count=1,
                current_head=resolved['head'], maximum_requests=40, maximum_bytes=MAX_BYTES,
                seven_current_fields_equal=True, pending_resolved_without_retry=True,
                actual_dedicated_volume_guard_unmodified=True, lost_ack_executed=True, mobile_executed=False)
