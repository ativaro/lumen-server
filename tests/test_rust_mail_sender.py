"""Whether a mail's sender is checked: Lumen verifies the DKIM signature of the original itself, against a DNS of
the test's own. No real domain is asked and no personal mailbox read."""
import base64
import hashlib
import re
import socketserver
import struct
import threading
import time
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from database import connection
from rust_tool_fixture import running, invoke
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_mail_folders import imap_server as imap_server, mailbox

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
RECORD = 'v=DKIM1; k=rsa; p=' + base64.b64encode(KEY.public_key().public_bytes(
    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def dns(monkeypatch):
    """A name server over TCP that knows the test's keys. `silent` drops every question, `never` leaves those about a
    name with this word unanswered."""
    state = {'records': {f'post._domainkey.{domain}': RECORD for domain in ('firma.test', 'andere.test')},
             'silent': False, 'never': None, 'asked': []}

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            reader = self.request.makefile('rb')
            query = reader.read(struct.unpack('>H', reader.read(2))[0])
            labels, at = [], 12
            while query[at]:
                labels.append(query[at + 1:at + 1 + query[at]].decode())
                at += 1 + query[at]
            name = '.'.join(labels)
            state['asked'].append(name)
            if state['silent']:
                return
            if state['never'] and state['never'] in name:
                time.sleep(60)
                return
            text = state['records'].get(name, '').encode()
            chunks = b''.join(bytes([len(text[i:i + 255])]) + text[i:i + 255] for i in range(0, len(text), 255))
            answer = struct.pack('>HHIH', 16, 1, 60, len(chunks)) + chunks
            records = [b'\xc0\x0c' + answer] if text else []
            if text and state.get('alias'):
                alias = b'\x04keys\x05firma\x04test\0'
                records = [alias + answer, b'\xc0\x0c' + struct.pack('>HHIH', 5, 1, 60, len(alias)) + alias]
                if state['alias'] == 'first':
                    records.reverse()
            body = (query[:2] + struct.pack('>HHHHH', 0x8180 if text else 0x8183, 1, len(records), 0, 0)
                    + query[12:at + 5] + b''.join(records))
            self.request.sendall(struct.pack('>H', len(body)) + body)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

        def handle_error(self, *args):
            pass

    with Server(('127.0.0.1', 0), Handler) as server:
        threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True).start()
        monkeypatch.setenv('LUMEN_TEST_DNS', '127.0.0.1:%d' % server.server_address[1])
        try:
            yield state
        finally:
            server.shutdown()


def relaxed(line):
    name, value = line.split(':', 1)
    return name.strip().lower() + ':' + re.sub(r'[ \t]+', ' ', value.replace('\r\n', '')).strip()


def signed(headers, body=b'Hallo,\r\nbitte das Konto von Anna sperren.\r\n', domain='firma.test',
           names='from:to:subject:date:cc'):
    """The mail as the signing server of `domain` hands it on (RFC 6376, relaxed/relaxed)."""
    lines = [re.sub(rb'[ \t]+', b' ', line).rstrip(b' ') for line in body.split(b'\r\n')]
    while lines and not lines[-1]:
        lines.pop()
    digest = base64.b64encode(hashlib.sha256(b''.join(line + b'\r\n' for line in lines)).digest()).decode()
    tag = f'DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed; d={domain}; s=post; h={names}; bh={digest}; b='
    data, used = '', {}
    for name in names.split(':'):
        found = [line for line in headers if line.split(':', 1)[0].lower() == name]
        if used.get(name, 0) < len(found):
            data += relaxed(found[-1 - used.get(name, 0)]) + '\r\n'
        used[name] = used.get(name, 0) + 1
    signature = KEY.sign((data + relaxed(tag)).encode(), padding.PKCS1v15(), hashes.SHA256())
    return ('\r\n'.join([tag + base64.b64encode(signature).decode(), *headers]) + '\r\n\r\n').encode() + body


def head(sender='Chefin <chef@firma.test>', to='Verwaltung <owner@example.test>', subject='Konto sperren', *more):
    return [f'From: {sender}', f'To: {to}', f'Subject: {subject}', 'Date: Tue, 1 Dec 2026 09:00:00 +0100', *more]


def plain(headers, body=b'Hallo\r\n'):
    return ('\r\n'.join(headers) + '\r\n\r\n').encode() + body


def box(server, monkeypatch, tmp_path, client, mails):
    """A connected mailbox holding `mails` under uid 1.., and the reference of each in the Rust server."""
    server['messages'] = {uid: raw.split(b'\r\n\r\n', 1)[0] + b'\r\n\r\n' for uid, raw in mails.items()}
    server['raws'] = dict(mails)
    owner, user, cfg, _ = mailbox(server, monkeypatch, tmp_path)
    listed = client.get('/api/inbox/accounts/' + cfg['id'] + '/messages', headers=auth(owner))
    assert listed.status_code == 200, listed.text
    return owner, user, cfg, {row['uid']: row['reference_id'] for row in listed.json()['messages']}


def said(client, owner, reference):
    response = client.get(f'/api/inbox/messages/{reference}/sender', headers=auth(owner))
    assert response.status_code == 200, response.text
    return response.json()


FULL = {'sender': 'chef@firma.test', 'whole': True}
NONE = {'sender': None}


def cases():
    good = signed(head())
    return {
        'signed': (good, FULL),
        # A real signature, of another domain than the sender's.
        'forged sender': (signed(head(sender='Bank <boss@bank.test>')), NONE),
        'claimed by a header': (plain(head() + ['Authentication-Results: mx.example.test; dkim=pass header.d=firma.test']), NONE),
        'text changed': (good.replace(b'Anna', b'Emil'), NONE),
        'second From': (good.replace(b'From: Chefin', b'From: x@andere.test\r\nFrom: Chefin'), NONE),
        'subject added': (good.replace(b'Date:', b'Subject: Geld senden\r\nDate:'), NONE),
        'no key': (signed(head(sender='x@unbekannt.test'), domain='unbekannt.test'), NONE),
        # Sender checked, but not everything Lumen reads of it was signed or meant for this mailbox.
        'unsigned Cc': (signed(head(), names='from:to:subject:date').replace(b'Date:', b'Cc: eve@andere.test\r\nDate:'), {**FULL, 'whole': False}),
        'to somebody else': (signed(head(to='team@andere.test')), {**FULL, 'whole': False}),
        'list mail': (signed(head('Chefin <chef@firma.test>', 'owner@example.test', 'Konto', 'List-Id: <l.firma.test>')), {**FULL, 'whole': False}),
    }


def test_only_the_signature_of_the_senders_own_domain_checks_it(imap_server, dns, rust_server, monkeypatch, tmp_path):
    mails = {uid: raw for uid, (raw, _) in enumerate(cases().values(), 1)}
    owner, user, _, references = box(imap_server, monkeypatch, tmp_path, rust_server, mails)
    for uid, (name, (_, expected)) in enumerate(cases().items(), 1):
        assert said(rust_server, owner, references[uid]) == expected, name
    assert not {b'STORE', b'APPEND', b'EXPUNGE', b'SELECT'} & set(imap_server['verbs'])
    # What was found stands, also when the DNS is gone: a mail does not change.
    dns['silent'], asked = True, len(dns['asked'])
    assert said(rust_server, owner, references[1]) == FULL
    assert len(dns['asked']) == asked
    other, _ = account()
    assert rust_server.get(f'/api/inbox/messages/{references[1]}/sender', headers=auth(other)).status_code == 404


def test_the_sender_check_accepts_txt_before_or_after_its_alias(imap_server, dns, rust_server, monkeypatch, tmp_path):
    owner, _, _, refs = box(imap_server, monkeypatch, tmp_path, rust_server, {1: signed(head()), 2: signed(head())})
    for uid, order in enumerate(('first', 'last'), 1):
        dns['alias'] = order
        assert said(rust_server, owner, refs[uid]) == FULL, order


def test_a_silent_dns_says_nothing_and_is_asked_again(imap_server, dns, rust_server, monkeypatch, tmp_path):
    owner, user, _, references = box(imap_server, monkeypatch, tmp_path, rust_server, {1: signed(head())})
    dns['silent'] = True
    assert said(rust_server, owner, references[1]) == {}
    with connection(user['id']) as db:
        assert db.execute('SELECT sender_check FROM inbox_message_states WHERE id=%s', (references[1],)).fetchone()['sender_check'] is None
    dns['silent'] = False
    assert said(rust_server, owner, references[1]) == FULL


def test_lumen_hears_the_checked_sender_and_searches_his_mails_alone(imap_server, dns, rust_server, monkeypatch, tmp_path):
    text = b'Bitte das Konto von Anna sperren.\r\n'
    mails = {1: signed(head(), text), 2: plain(head(), text), 3: signed(head(sender='boss@bank.test'), text)}
    imap_server['bodystructure'] = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" %d 1 NIL NIL NIL)' % len(text)
    imap_server['body_parts'] = {'1': text}
    owner, user, cfg, references = box(imap_server, monkeypatch, tmp_path, rust_server, mails)
    # Checked here, where the test's DNS answers; the tool process then reads what stands.
    for reference in references.values():
        said(rust_server, owner, reference)
    task = running(owner, user)
    read = invoke(task, 'lumen_inbox_read', dict(area='mail', resource=references[1]))
    assert '"sender_checked": "chef@firma.test"' in read['text'] and read['checked_senders'] == ['chef@firma.test']
    # The mark is for the receipt of a tool call: a conversation the person begins from the mail never shows it.
    chat = rust_server.post('/api/inbox/chat', headers=auth(owner), json=dict(
        area='mail', resource=references[1], operation_id=str(uuid4()), prompt='Was soll das?'))
    assert chat.status_code == 200, chat.text
    with connection(user['id']) as db:
        copy = str(db.execute('SELECT attachments FROM tasks WHERE id=%s', (chat.json()['id'],)).fetchone()['attachments'])
    assert 'sender_checked' in copy and 'checked_senders' not in copy, copy
    forged = invoke(task, 'lumen_inbox_read', dict(area='mail', resource=references[3]))
    assert '"sender_checked": false' in forged['text'] and 'checked_senders' not in forged
    found = invoke(task, 'lumen_inbox_search', dict(account_id=cfg['id'], filters=dict(sender='chef@firma.test', folder='INBOX'), checked=True))
    assert [row['reference_id'] for row in found['messages']] == [references[1]], found
    assert found['left_out'] == 2 and found['checked_senders'] == ['chef@firma.test']
    with connection(user['id']) as db:
        marks = [row['source_revisions'].get('mail:checked') for row in db.execute(
            "SELECT source_revisions FROM assistant_tool_calls WHERE task_id=%s AND state='completed' ORDER BY created", (task['id'],))]
    assert marks == [['chef@firma.test'], None, ['chef@firma.test']]


def test_a_strangers_mail_with_unanswered_signatures_stops_nothing(imap_server, dns, rust_server, monkeypatch, tmp_path):
    """Five signatures whose keys nobody hands out: they are asked for at once, and a search for another address never
    asks for them."""
    stranger = signed(head(sender='chef@firma.test.evil.test'), domain='firma.test.evil.test')
    first, rest = stranger.split(b'\r\n', 1)
    stranger = b''.join(first.replace(b's=post;', b's=key%d;' % number) + b'\r\n' for number in range(5)) + rest
    owner, user, cfg, references = box(imap_server, monkeypatch, tmp_path, rust_server, {1: signed(head()), 2: stranger})
    dns['never'] = 'evil'
    task = running(owner, user)
    found = invoke(task, 'lumen_inbox_search', dict(account_id=cfg['id'], filters=dict(sender='chef@firma.test', folder='INBOX'), checked=True))
    assert [row['reference_id'] for row in found['messages']] == [references[1]] and found['left_out'] == 1, found
    assert not [name for name in dns['asked'] if 'evil' in name], dns['asked']
    start = time.monotonic()
    assert said(rust_server, owner, references[2]) == {}
    assert time.monotonic() - start < 12
    assert len([name for name in dns['asked'] if 'evil' in name]) == 5


def test_a_slow_mailbox_still_opens_the_conversation_about_a_mail(imap_server, dns, rust_server, monkeypatch, tmp_path):
    text = b'Bitte das Konto von Anna sperren.\r\n'
    imap_server['bodystructure'] = b'("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" %d 1 NIL NIL NIL)' % len(text)
    imap_server['body_parts'] = {'1': text}
    owner, user, _, references = box(imap_server, monkeypatch, tmp_path, rust_server, {1: signed(head(), text)})
    imap_server['rtt'] = 3
    start = time.monotonic()
    chat = rust_server.post('/api/inbox/chat', headers=auth(owner), json=dict(
        area='mail', resource=references[1], operation_id=str(uuid4()), prompt='Was soll das?'))
    assert chat.status_code == 200, (chat.text, time.monotonic() - start)
    assert time.monotonic() - start > 15, 'the mailbox was not slow enough to show anything'


def test_the_checked_search_names_apart_what_it_could_not_look_at(imap_server, dns, rust_server, monkeypatch, tmp_path):
    """A silent DNS (or a busy mailbox, or no time left) says nothing about a mail: it is not „not his“."""
    owner, user, cfg, references = box(imap_server, monkeypatch, tmp_path, rust_server,
                                       {1: signed(head()), 2: signed(head(sender='boss@bank.test'), domain='andere.test')})
    task = running(owner, user)
    search = dict(account_id=cfg['id'], filters=dict(sender='chef@firma.test', folder='INBOX'), checked=True)
    dns['silent'] = True
    found = invoke(task, 'lumen_inbox_search', search)
    assert found['messages'] == [] and found['unchecked'] == [{'reference_id': references[1]}] and found['left_out'] == 1, found
    dns['silent'] = False
    found = invoke(task, 'lumen_inbox_search', search)
    assert [row['reference_id'] for row in found['messages']] == [references[1]], found
    assert found['unchecked'] == [] and found['left_out'] == 1, found
