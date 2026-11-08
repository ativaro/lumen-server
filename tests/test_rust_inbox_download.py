"""Native streamed attachments over verified IMAP TLS, without a personal mailbox."""
import base64
import quopri
import threading
import time

import httpx
import pytest

from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mail_body import leaf
from test_rust_mail_folders import imap_server as imap_server, mailbox


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def attachment(server, raw, encoding='8BIT', name='../Grüsse.bin'):
    server['messages'] = {1: b'Subject: attachment\r\n\r\n'}
    server['body_parts'] = {'1': raw}
    server['bodystructure'] = leaf('application/octet-stream', raw, encoding, name=name)


def path(config, part=0):
    return f'/api/inbox/accounts/{config["id"]}/messages/1/attachments/{part}'


@pytest.mark.parametrize('encoding', ['8BIT', 'BASE64', 'QUOTED-PRINTABLE'])
def test_exact_stream_and_safe_filename(imap_server, rust_server, monkeypatch, tmp_path, encoding):
    original = bytes(range(256)) * 3100
    raw = {'8BIT': original, 'BASE64': base64.encodebytes(original),
           'QUOTED-PRINTABLE': quopri.encodestring(original)}[encoding]
    attachment(imap_server, raw, encoding)
    owner, _, config, _ = mailbox(imap_server, monkeypatch, tmp_path)
    reply = rust_server.get(path(config), headers=auth(owner), params={'validity': 7})
    assert reply.status_code == 200, reply.text[:200]
    assert reply.content == original
    assert reply.headers['content-disposition'] == "attachment; filename*=UTF-8''Gr%C3%BCsse%2Ebin"
    assert reply.headers['cache-control'] == 'no-store'
    assert reply.headers['x-content-type-options'] == 'nosniff'
    assert len(imap_server['parts_read']) >= 4


def test_invalid_source_fails_before_stream(imap_server, rust_server, monkeypatch, tmp_path):
    attachment(imap_server, b'original')
    owner, _, config, _ = mailbox(imap_server, monkeypatch, tmp_path)
    foreign, _ = account()
    assert rust_server.get(path(config), headers=auth(foreign), params={'validity': 7}).status_code == 404
    for part, validity, status in [(0, 8, 409), (1, 7, 404), (1000, 7, 422)]:
        reply = rust_server.get(path(config, part), headers=auth(owner), params={'validity': validity})
        assert reply.status_code == status, reply.text
    assert not imap_server.get('parts_read')


def test_revocation_during_chunk_fetch_sends_no_chunk(imap_server, rust_server, monkeypatch, tmp_path):
    attachment(imap_server, b'private payload')
    owner, _, config, _ = mailbox(imap_server, monkeypatch, tmp_path)
    imap_server['on_part'] = lambda _: owner.delete('/api/inbox/accounts/' + config['id']).raise_for_status()
    with rust_server.stream('GET', path(config), headers=auth(owner), params={'validity': 7}) as reply:
        assert reply.status_code == 200
        chunks = []
        with pytest.raises(httpx.RemoteProtocolError):
            chunks.extend(reply.iter_bytes())
        assert chunks == []


def test_client_disconnect_stops_remaining_fetches(imap_server, rust_server, monkeypatch, tmp_path):
    attachment(imap_server, b'A' * (4 * 1024 * 1024))
    owner, _, config, _ = mailbox(imap_server, monkeypatch, tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def hold_second(_):
        calls.append(1)
        if len(calls) == 2:
            entered.set()
            assert release.wait(3)

    imap_server['on_part'] = hold_second
    try:
        with rust_server.stream('GET', path(config), headers=auth(owner), params={'validity': 7}) as reply:
            stream = reply.iter_bytes()
            assert next(stream)
            assert entered.wait(2)
        release.set()
        deadline = time.monotonic() + 2
        while True:
            probe = rust_server.get(path(config, 1), headers=auth(owner), params={'validity': 7})
            if probe.status_code != 429:
                break
            assert time.monotonic() < deadline, 'Cancelled download retains the account lease'
            time.sleep(.02)
        assert probe.status_code == 404, probe.text
        assert len(calls) == 2
    finally:
        release.set()
