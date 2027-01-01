"""Actual verified TLS/STARTTLS, original envelopes and live revocation; no personal mailbox."""
import ipaddress
import re
import select
import socket
import socketserver
import ssl
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from test_auth import account
from test_inbox import setup, point_target, SECRET
from test_rust_api import rust_server as rust_server, auth


@pytest.fixture(params=['ssl', 'starttls'])
def imap_server(request, monkeypatch, tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(('192.0.2.1', 9))
        host = probe.getsockname()[0]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Synthetic Lumen CA')])
    now = datetime.now(timezone.utc)
    ca = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True).add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False).sign(key, hashes.SHA256())
    ca_file = tmp_path / 'ca.pem'
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    contexts = []
    for index, address in enumerate((host, '192.0.2.99')):
        leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cert = x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, address)])).issuer_name(name).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), False).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False).sign(key, hashes.SHA256())
        cert_file, key_file = tmp_path / f'cert{index}.pem', tmp_path / f'leaf{index}.key'
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        key_file.chmod(0o600)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert_file, key_file)
        contexts.append(ctx)
    monkeypatch.setenv('SSL_CERT_FILE', str(ca_file))
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path / 'key'))
    state = {'wrong_certificate': False, 'reject': False, 'oversized': False, 'blocked': False, 'logins': 0, 'lists': 0, 'verbs': [], 'count': 0, 'delay': 0}
    state['ready'], state['release'] = threading.Event(), threading.Event()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                stream = self.request
                selected_folder = 'INBOX'
                state.setdefault('connects', []).append(time.monotonic())
                if state.get('down'):  # the server is restarting
                    return
                if request.param == 'ssl':
                    stream = contexts[int(state['wrong_certificate'])].wrap_socket(stream, server_side=True)
                # Weak: a connection the handler gives up must still close.
                state.setdefault('streams', weakref.WeakSet()).add(stream)
                reader = stream.makefile('rb')
                stream.sendall(b'* OK synthetic IMAP ready\r\n')
                while line := reader.readline(65536):
                    tag, command = line.rstrip(b'\r\n').split(b' ', 1)
                    verb = command.split(b' ', 1)[0].upper()
                    state['verbs'].append(verb)
                    if state.pop('hang_up', False):  # the provider closed the connection while it was idle
                        stream.shutdown(socket.SHUT_RDWR)
                        return
                    # 'rtt' and 'login_delay' (seconds) stand for a provider's round trip and its slow sign-in.
                    time.sleep(state.get('rtt', 0) + (state.get('login_delay', 0) if verb == b'LOGIN' else 0))
                    if command.upper().startswith((b'UID STORE ', b'UID EXPUNGE ', b'UID SEARCH ', b'UID MOVE ')):
                        state.setdefault('commands', []).append(command)
                    # 'refuse' names commands the provider turns down with a tagged NO, e.g. while it throttles.
                    if (command.split()[1].upper() if verb == b'UID' else verb) in state.get('refuse', ()):
                        stream.sendall(tag + b' NO try again later\r\n')
                        continue
                    if verb == b'STARTTLS':
                        stream.sendall(tag + b' OK start TLS\r\n')
                        reader.close()
                        stream = contexts[int(state['wrong_certificate'])].wrap_socket(stream, server_side=True)
                        reader = stream.makefile('rb')
                    elif verb == b'CAPABILITY':
                        stream.sendall(b'* CAPABILITY IMAP4rev1 STARTTLS'+(b' MOVE UIDPLUS' if state.get('allow_move') else b' UIDPLUS' if state.get('uidplus') else b'')+(b' IDLE' if state.get('idle') else b'')+b'\r\n' + tag + b' OK capability\r\n')
                    elif verb == b'LOGIN':
                        assert isinstance(stream, ssl.SSLSocket)
                        assert b'synthetic-user' in command
                        state['logins'] += 1
                        wrong = state['reject'] or state.get('password', SECRET).encode() not in command
                        stream.sendall(tag + (b' NO rejected\r\n' if wrong else b' OK login\r\n'))
                    elif verb in (b'EXAMINE', b'SELECT'):
                        assert verb == b'EXAMINE' or state.get('allow_write')
                        selected_folder=command.split(b' ',1)[1].decode().strip(chr(34))
                        validity=str(state.get('validity',8 if state.get('allow_move') and selected_folder!='INBOX' else 7)).encode()
                        exists=b'40' if 'read_mail' in state or state.get('messages') else b'0'
                        stream.sendall(b'* FLAGS (\\Seen \\Flagged)\r\n* '+exists+b' EXISTS\r\n* OK [UIDVALIDITY '+validity+b'] stable\r\n'+tag+b' OK selected\r\n')
                    elif command.upper().startswith(b'UID SEARCH '):
                        state.setdefault('searches',[]).append(command)
                        messages=state['read_mail'](selected_folder) if 'read_mail' in state else {uid:{'header':raw,'structure':state.get('bodystructure'),'parts':state.get('body_parts',{})} for uid,raw in state.get('messages',{}).items()}
                        ids=sorted(messages)
                        exact=re.search(rb'^UID SEARCH UID ([0-9,]+)( DELETED)?$',command)
                        if exact:ids=[v for v in ids if v in {int(n) for n in exact[1].split(b',')}]
                        if exact and exact[2]:ids=[v for v in ids if b'\\Deleted' in state.get('flags',{}).get((selected_folder,v),b'').split()]
                        before=re.search(rb'UID 1:(\d+)',command)
                        if before:
                            ids=[v for v in ids if v<=int(before[1])]
                        stream.sendall(b'* SEARCH '+b' '.join(str(v).encode() for v in ids)+b'\r\n'+tag+b' OK searched\r\n')
                    elif command.upper().startswith(b'UID STORE '):
                        assert state.get('allow_write')
                        state['changes']=state.get('changes',0)+1
                        if state.get('store_delay'):time.sleep(state['store_delay'])
                        ids=[int(v) for v in command.split(b' ',4)[2].split(b',')]
                        for uid in ids:
                            current=state.setdefault('flags',{}).get((selected_folder,uid),b'\\Seen' if uid%2 else b'\\Flagged')
                            flag=next(v for v in (b'\\Seen',b'\\Deleted',b'\\Flagged') if v in command)
                            flags=set(current.split());flags.add(flag) if b'+FLAGS' in command else flags.discard(flag)
                            state['flags'][(selected_folder,uid)]=b' '.join(sorted(flags))
                        if state.get('disconnect_after_change'):return
                        stream.sendall(tag+b' OK stored\r\n')
                    elif command.upper().startswith(b'UID EXPUNGE '):
                        assert state.get('allow_write')
                        ids=[int(v) for v in command.split(b' ',2)[2].split(b',')]
                        # 'drop_expunge': the connection breaks before the answer, after 'expunged' of them are gone.
                        drop=state.pop('drop_expunge',None)
                        for uid in ids[:drop]:
                            if uid!=state.get('stubborn') and b'\\Deleted' in state.get('flags',{}).get((selected_folder,uid),b'').split():
                                state['messages'].pop(uid,None)
                        if drop is not None:
                            # 'down_after_drop': and the server takes no further connection.
                            state['down']=state.get('down_after_drop',False)
                            return
                        # 'stubborn': answered OK, but this one is still there.
                        stream.sendall(b''.join(b'* 1 EXPUNGE\r\n' for _ in ids)+tag+b' OK expunged\r\n')
                    elif command.upper().startswith(b'UID MOVE '):
                        assert state.get('allow_write') and state.get('allow_move')
                        state['changes']=state.get('changes',0)+1
                        ids=[int(v) for v in command.split(b' ',3)[2].split(b',')]
                        destination=command.split(b' ',3)[3].decode().strip(chr(34))
                        source=state['mailboxes'].setdefault(selected_folder,{})
                        dest=state['mailboxes'].setdefault(destination,{})
                        flags=state.setdefault('flags',{})
                        for uid in ids:
                            dest[uid+100]=source.pop(uid)
                            flags[(destination,uid+100)]=flags.get((selected_folder,uid),b'\\Seen' if uid%2 else b'\\Flagged')
                        if state.get('disconnect_after_change'):return
                        mapping=b' '.join([b'8',b','.join(str(v).encode() for v in ids),b','.join(str(v+100).encode() for v in ids)])
                        if state.get('invalid_mapping'):mapping=b'8 999 100'
                        stream.sendall(tag+b' OK [COPYUID '+mapping+b'] moved\r\n')
                    elif command.upper().startswith(b'UID FETCH '):
                        state['fetches']=state.get('fetches',0)+1
                        ids=[int(v) for v in command.split(b' ',3)[2].split(b',')]
                        if state.get('blocked'):
                            state['ready'].set()
                            if not state['release'].wait(4):
                                return
                        fields=b'HEADER.FIELDS (SUBJECT FROM TO CC REPLY-TO DATE MESSAGE-ID IN-REPLY-TO REFERENCES)'
                        messages=state['read_mail'](selected_folder) if 'read_mail' in state else {uid:{'header':raw,'structure':state.get('bodystructure'),'parts':state.get('body_parts',{})} for uid,raw in state.get('messages',{}).items()}
                        for uid,raw in state.get('raws',{}).items():
                            messages.setdefault(uid,{}).setdefault('raw',raw)
                        for uid in reversed(ids):
                            state.setdefault('calls',[]).append({'uid':uid,'folder':selected_folder})
                            if uid not in messages:
                                continue
                            flags=state.get('flags',{}).get((selected_folder,uid),b'\\Seen' if uid%2 else b'\\Flagged')
                            actual=999999 if state.get('wrong_uid') else uid
                            payload=b'* 1 FETCH (UID '+str(actual).encode()+b' FLAGS ('+flags+b')'
                            if b'HEADER.FIELDS' in command:
                                raw=messages[uid]['header']
                                if b'AUTO-SUBMITTED' not in command:  # a server sends only the fields asked for
                                    raw=re.sub(rb'(?im)^auto-submitted:[^\r\n]*\r\n',b'',raw)
                                payload+=b' BODY['+fields+b'] {'+str(len(raw)).encode()+b'}\r\n'+raw
                            if b'BODYSTRUCTURE' in command:
                                payload+=b' BODYSTRUCTURE '+messages[uid]['structure']
                            # The original, as the sender check reads it.
                            if b'RFC822.SIZE' in command:
                                payload+=b' RFC822.SIZE '+str(len(messages[uid]['raw'])).encode()+b' INTERNALDATE "01-Dec-2026 09:00:05 +0100"'
                            for offset,amount in re.findall(rb'BODY.PEEK\[\]<([0-9]+)\.([0-9]+)>',command):
                                raw=messages[uid]['raw'][int(offset):int(offset)+int(amount)]
                                payload+=b' BODY[]<'+offset+b'> {'+str(len(raw)).encode()+b'}\r\n'+raw
                            for section,offset,amount in re.findall(rb'BODY.PEEK\[([0-9.]+)\]<([0-9]+)\.([0-9]+)>',command):
                                state.setdefault('parts_read',[]).append(section.decode())
                                if state.get('drop_part_once')==section.decode():
                                    state['drop_part_once']=None
                                    return
                                if state.get('on_part'):
                                    state['on_part'](section.decode())
                                raw=messages[uid]['parts'][section.decode()][int(offset):int(offset)+int(amount)]
                                payload+=b' BODY['+section+b']<'+offset+b'> {'+str(len(raw)).encode()+b'}\r\n'+raw
                            stream.sendall(payload+b')\r\n')
                        stream.sendall(tag+b' OK fetched\r\n')
                    elif verb == b'LIST':
                        state['lists'] += 1
                        if state['delay']:
                            time.sleep(state['delay'])
                        if state['blocked']:
                            state['ready'].set()
                            if not state['release'].wait(4):
                                return
                        if 'folder_lines' in state:
                            stream.sendall(b''.join(state['folder_lines']))
                        elif state['oversized']:
                            stream.sendall(b'* LIST () "/" {524288000}\r\n')
                        elif state['count']:
                            for i in range(state['count']):
                                stream.sendall(f'* LIST () "/" "Folder {i}"\r\n'.encode())
                        else:
                            stream.sendall(b'* LIST (\\Noselect) "/" "Hidden"\r\n* LIST () "/" "inbox"\r\n* LIST () "/" "A&-B"\r\n* LIST () "/" "&U,BTFw-"\r\n* LIST () "/" {7}\r\nArchive\r\n')
                        stream.sendall(tag + b' OK listed\r\n')
                    elif verb == b'IDLE' and state.get('idle'):
                        # Raising `arrived` says to everyone who waits that mail came (ssl only: `pending`).
                        stream.sendall(b'+ idling\r\n')
                        told = state.get('arrived', 0)
                        state.setdefault('idling', set()).add(stream)
                        try:
                            while not (stream.pending() or select.select([stream], [], [], .02)[0]):
                                if state.get('arrived', 0) != told:
                                    told = state['arrived']
                                    stream.sendall(f"* {len(state['messages'])} EXISTS\r\n".encode())
                        finally:
                            state['idling'].discard(stream)
                        if not reader.readline():  # DONE, or the watch has gone
                            return
                        stream.sendall(tag + b' OK idled\r\n')
                    elif verb == b'LOGOUT':
                        stream.sendall(b'* BYE\r\n' + tag + b' OK bye\r\n')
                        return
                    else:
                        raise AssertionError('Unexpected IMAP command')
            except (OSError, ValueError):
                pass

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        def handle_error(self, *args):
            pass
    with Server((host, 0), Handler) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
        thread.start()
        state.update(host=host, port=server.server_address[1], tls=request.param)
        try:
            yield state
        finally:
            state['release'].set()
            server.shutdown()
            thread.join(timeout=2)


def mailbox(server, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    point_target(cfg['imap_target'], server['host'], server['port'], server['tls'])
    return owner, user, cfg, '/api/inbox/accounts/' + cfg['id'] + '/folders'


def test_folder_protocol_matches_existing_api(imap_server, rust_server, monkeypatch, tmp_path):
    owner, _, _, path = mailbox(imap_server, monkeypatch, tmp_path)
    expected = owner.get(path)
    assert expected.status_code == 200, expected.text
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == expected.json()
    assert [f['name'] for f in actual.json()['folders']] == ['inbox', 'A&B', '台北', 'Archive']
    assert SECRET not in actual.text and 'LOGIN' not in actual.text
    assert not set(imap_server['verbs']) & {b'SELECT', b'STORE', b'APPEND', b'EXPUNGE'}


def test_folder_limits_auth_and_certificate_failure_are_closed(imap_server, rust_server, monkeypatch, tmp_path):
    owner, _, _, path = mailbox(imap_server, monkeypatch, tmp_path)
    def closed(flag, status):
        imap_server[flag] = True
        result = rust_server.get(path, headers=auth(owner))
        assert result.status_code == status, result.text
        assert SECRET not in result.text and '524288000' not in result.text
        imap_server[flag] = False

    closed('oversized', 502)
    closed('wrong_certificate', 502)
    imap_server['count'] = 201
    result = rust_server.get(path, headers=auth(owner))
    assert result.status_code == 200, result.text
    assert len(result.json()['folders']) == 200 and result.json()['truncated']
    # Last, because a refused password ends the sign-in until she gives a new one or checks the connection.
    closed('reject', 424)


def test_folder_read_rechecks_revocation_and_serializes_readers(imap_server, rust_server, monkeypatch, tmp_path):
    owner, _, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    foreign, _ = account()
    assert rust_server.get(path, headers=auth(foreign)).status_code == 404
    imap_server['blocked'] = True
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(rust_server.get, path, headers=auth(owner))
        assert imap_server['ready'].wait(2)
        second = executor.submit(rust_server.get, path, headers=auth(owner))
        time.sleep(.5)
        assert not second.done() and imap_server['lists'] == 1, 'the second request waits for its turn'
        owner.delete('/api/inbox/accounts/' + cfg['id']).raise_for_status()
        later = second.result(timeout=3)
        imap_server['release'].set()
        result = first.result(timeout=3)
    assert result.status_code == 404 and SECRET not in result.text
    assert later.status_code == 404 and imap_server['lists'] == 1


def test_independent_mail_reads_leave_pool_capacity_for_final_checks(imap_server, rust_server, monkeypatch, tmp_path):
    owner, _, cfg, path = mailbox(imap_server, monkeypatch, tmp_path)
    readers = [(owner, path)]
    for _ in range(9):
        client, _ = account()
        body = {**cfg, 'id': str(uuid4())}
        client.post('/api/inbox/accounts', json=body).raise_for_status()
        readers.append((client, '/api/inbox/accounts/' + body['id'] + '/folders'))
    imap_server['delay'] = .2
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(rust_server.get, route, headers=auth(client)) for client, route in readers]
        results = [future.result(timeout=4) for future in futures]
    assert [result.status_code for result in results] == [200] * len(results)
