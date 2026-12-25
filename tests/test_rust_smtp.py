"""Actual TLS/STARTTLS mail checks authenticate and issue NOOP, never DATA."""
import base64
import hmac
import socket
import socketserver
import ssl
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from database import connection
from test_inbox import SECRET, point_target
from test_rust_api import rust_server as rust_server, auth
from test_rust_mail_folders import imap_server as imap_server, mailbox


@pytest.fixture
def smtp_server(imap_server, tmp_path):
    state = dict(auth='PLAIN', logins=0, wrong_certificate=False, reject=False, block=False, verbs=[])
    state['waiting'], state['release'] = threading.Event(), threading.Event()
    contexts = []
    for n in (0,1):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tmp_path/f'cert{n}.pem',tmp_path/f'leaf{n}.key')
        contexts.append(context)

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            state['connections'] = state.get('connections', 0) + 1
            if state.get('down'):  # gone before it greets: an outage
                return
            try:
                stream = self.request
                if imap_server['tls'] == 'ssl':
                    stream = contexts[int(state['wrong_certificate'])].wrap_socket(stream,server_side=True)
                reader = stream.makefile('rb')
                stream.sendall(b'220 synthetic SMTP\r\n')
                while line := reader.readline(8193):
                    if len(line)>8192:
                        return
                    verb = line.split(b' ',1)[0].strip().upper()
                    state['verbs'].append(verb)
                    if verb == b'EHLO':
                        size=(b'250-SIZE '+str(state.get('size',2000000)).encode()+b'\r\n') if state.get('delivery') else b''
                        stream.sendall(b'250-local\r\n250-STARTTLS\r\n'+size+b'250 '+(b'auth ' if state.get('lowercase') else b'AUTH ')+state['auth'].encode()+b'\r\n')
                    elif verb == b'STARTTLS':
                        stream.sendall(b'220 ready\r\n')
                        reader.close()
                        stream = contexts[int(state['wrong_certificate'])].wrap_socket(stream,server_side=True)
                        reader = stream.makefile('rb')
                    elif verb == b'AUTH':
                        assert isinstance(stream,ssl.SSLSocket)
                        fields = line.strip().split(b' ')
                        if fields[1] == b'PLAIN':
                            valid = base64.b64decode(fields[2]) == b'\0synthetic-user\0'+SECRET.encode()
                        elif fields[1] == b'LOGIN':
                            # Python smtplib sends the username with AUTH; Rust can use the challenge.
                            if len(fields)==3:
                                username = base64.b64decode(fields[2])
                            else:
                                stream.sendall(b'334 VXNlcm5hbWU6\r\n')
                                username = base64.b64decode(reader.readline().strip())
                            stream.sendall(b'334 UGFzc3dvcmQ6\r\n')
                            valid = username == b'synthetic-user' and base64.b64decode(reader.readline().strip()) == SECRET.encode()
                        elif fields[1] == b'CRAM-MD5':
                            challenge = b'<synthetic@local.test>'
                            stream.sendall(b'334 '+base64.b64encode(challenge)+b'\r\n')
                            expected = b'synthetic-user '+hmac.new(SECRET.encode(),challenge,'md5').hexdigest().encode()
                            valid = base64.b64decode(reader.readline().strip()) == expected
                        else:
                            raise AssertionError('Unexpected authentication mechanism')
                        state['logins'] += 1
                        if state.get('busy_login'):
                            stream.sendall(b'454 try again later\r\n')
                            continue
                        stream.sendall(b'235 authenticated\r\n' if valid and not state['reject'] else b'535 rejected\r\n')
                    elif verb == b'NOOP':
                        if state['block']:
                            state['waiting_count'] = state.get('waiting_count',0)+1
                            state['waiting'].set()
                            state['release'].wait(4)
                        stream.sendall(b'250 ok\r\n')
                    elif state.get('delivery') and verb == b'MAIL':
                        if state.pop('hold_mail', False):  # this one hangs until the test lets it go
                            state['waiting'].set()
                            state['release'].wait(30)
                        state.setdefault('senders',[]).append(line.strip())
                        stream.sendall(b'550 sender rejected\r\n' if state.get('reject_sender') else b'250 sender ok\r\n')
                    elif state.get('delivery') and verb == b'RCPT':
                        state.setdefault('recipients',[]).append(line.strip())
                        stream.sendall(b'550 recipient rejected\r\n' if state.get('reject_recipient') else b'250 recipient ok\r\n')
                    elif state.get('delivery') and verb == b'DATA':
                        if state.get('refuse_data'):
                            stream.sendall(b'554 no content\r\n')
                            continue
                        stream.sendall(b'354 send content\r\n')
                        if state.get('cut_body'):  # gone in the middle of the body, with a reset
                            reader.readline(8193)
                            stream.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
                            reader.close()
                            stream.close()
                            return
                        chunks=[]; size=0
                        while True:
                            part=reader.readline(8193)
                            if not part:return
                            if part==b'.\r\n':break
                            if part.startswith(b'..'):part=part[1:]
                            size+=len(part)
                            assert size<=2000000 and len(part)<=998
                            chunks.append(part)
                        state.setdefault('messages',[]).append(b''.join(chunks))
                        if state.get('lost_reply'):return
                        stream.sendall(state.get('dot_reply', b'250 accepted\r\n'))
                    else:
                        raise AssertionError('The check must not send mail')
            except (OSError,ValueError):
                pass

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True
        def handle_error(self,*args):
            state['unexpected'] = True

    with Server((imap_server['host'],0),Handler) as server:
        state['host'], state['port'] = server.server_address
        thread = threading.Thread(target=lambda:server.serve_forever(poll_interval=.05),daemon=True)
        thread.start()
        try:
            yield state
        finally:
            state['release'].set()
            server.shutdown()
            thread.join(timeout=2)


def configure(imap_server, smtp_server, monkeypatch, tmp_path):
    owner, user, config, _ = mailbox(imap_server,monkeypatch,tmp_path)
    point_target(config['smtp_target'], smtp_server['host'], smtp_server['port'], imap_server['tls'])
    return owner, user, config, '/api/inbox/accounts/'+config['id']+'/check'


def test_native_check_matches_python_without_sending(smtp_server, imap_server, request, monkeypatch, tmp_path):
    owner, _, _, path = configure(imap_server,smtp_server,monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    for mechanism in ('PLAIN','LOGIN','CRAM-MD5'):
        smtp_server['auth'] = mechanism
        expected = owner.post(path)
        actual = native.post(path,headers=auth(owner))
        assert expected.status_code == actual.status_code == 200, actual.text
        assert actual.json() == expected.json() == {'imap':True,'smtp':True}
    assert not smtp_server.get('unexpected')
    assert b'DATA' not in smtp_server['verbs'] and b'MAIL' not in smtp_server['verbs']
    smtp_server['lowercase'] = True
    assert native.post(path,headers=auth(owner)).json() == {'imap':True,'smtp':True}
    smtp_server['reject'] = True
    result = native.post(path,headers=auth(owner))
    assert result.status_code == 200 and result.json() == {'imap':True,'smtp':False}


def test_native_smtp_tls_failure_never_authenticates(smtp_server, imap_server, request, monkeypatch, tmp_path):
    owner, _, _, path = configure(imap_server,smtp_server,monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    smtp_server['wrong_certificate'] = True
    result = native.post(path,headers=auth(owner))
    assert result.status_code == 200 and result.json() == {'imap':True,'smtp':False}
    assert smtp_server['logins'] == 0


def test_native_check_stops_when_account_is_revoked(smtp_server, imap_server, request, monkeypatch, tmp_path):
    owner, user, config, path = configure(imap_server,smtp_server,monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    smtp_server['block'] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(native.post,path,headers=auth(owner))
        assert smtp_server['waiting'].wait(3)
        owner.delete('/api/inbox/accounts/'+config['id']).raise_for_status()
        denied = result.result(timeout=2)
        smtp_server['release'].set()
    assert denied.status_code == 404
    with connection(user['id']) as db:
        assert db.execute('SELECT checked_at FROM mail_accounts WHERE id=%s',(config['id'],)).fetchone()['checked_at'] is None


def test_simultaneous_checks_publish_without_lock_upgrade_deadlock(smtp_server, imap_server, request, monkeypatch, tmp_path):
    owner, _, _, path = configure(imap_server,smtp_server,monkeypatch,tmp_path)
    native = request.getfixturevalue('rust_server')
    smtp_server['block'] = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(native.post,path,headers=auth(owner)) for _ in range(2)]
        deadline = time.monotonic()+2
        while smtp_server.get('waiting_count',0)<2:
            assert time.monotonic()<deadline
            time.sleep(.01)
        smtp_server['release'].set()
        responses = [job.result(timeout=2) for job in jobs]
    assert [value.status_code for value in responses] == [200,200]
    assert all(value.json() == {'imap':True,'smtp':True} for value in responses)
