"""Native image authority, independent IP policy and real verified TLS responses."""
import base64
import http.server
import ipaddress
import json
import os
from pathlib import Path
import random
import socketserver
import ssl
import subprocess
import threading

import pytest

from server import mail_transport
from test_auth import account
from test_inbox import setup
from test_rust_api import auth, rust_server as rust_server
from test_rust_access import rust_test_database_url
from test_rust_mail_folders import imap_server as imap_server

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWQAAAABJRU5ErkJggg==')
TRANSITION_NETWORKS = tuple(ipaddress.ip_network(value) for value in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32"))


def message(monkeypatch, tmp_path, image):
    owner, _, config = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mail_transport, 'inbox', lambda *args: dict(
        uid=88, validity='1', folder='INBOX', subject='Images', sender='Sender',
        to='Owner', sent='', body='Text', external_images=[{'src': image, 'alt': 'Image'}]))
    reply = owner.get('/api/inbox/accounts/' + config['id'] + '/messages/88?validity=1')
    reply.raise_for_status()
    return owner, config, '/api/inbox/messages/' + reply.json()['reference_id'] + '/images/'


@pytest.mark.parametrize('address', ['https://127.0.0.1/a', 'https://169.254.169.254/a',
    'https://[::1]/a', 'https://localhost/a', 'http://example.test/a',
    'https://example.test:8443/a', 'https://user:secret@example.test/a'])
def test_private_images_and_foreign_mail_cannot_be_fetched(request, monkeypatch, tmp_path, address):
    owner, config, path = message(monkeypatch, tmp_path, address)
    native = request.getfixturevalue('rust_server')
    foreign, _ = account()
    assert native.get(path + '0', headers=auth(foreign)).status_code == 404
    assert native.get(path + '1', headers=auth(owner)).status_code == 404
    assert native.get(path + '0', headers=auth(owner)).status_code == 502
    owner.delete('/api/inbox/accounts/' + config['id']).raise_for_status()
    assert native.get(path + '0', headers=auth(owner)).status_code == 404


def test_verified_image_transport_and_independent_ip_boundaries(imap_server, monkeypatch, tmp_path):
    owner, config, path = message(monkeypatch, tmp_path, 'https://images.example.test/a.png')
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(dict(self.headers))
            self.send_response(302 if self.path == '/redirect' else 200)
            if self.path == '/redirect':
                self.send_header('Location', 'http://127.0.0.1/private')
            self.send_header('Content-Type', 'image/png')
            if self.path == '/chunked':
                self.send_header('Transfer-Encoding', 'chunked')
                self.end_headers()
                for block in [b'A' * 1024**2] * 8 + [b'A']:
                    self.wfile.write(f'{len(block):x}\r\n'.encode() + block + b'\r\n')
                self.wfile.write(b'0\r\n\r\n')
                return
            if self.path == '/encoding':
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(8 * 1024**2 + 1 if self.path == '/large' else len(PNG)))
            self.end_headers()
            if self.path != '/large':
                self.wfile.write(PNG)

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
        def handle_error(self, *args):
            pass

    with Server((imap_server['host'], 0), Handler) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tmp_path / 'cert0.pem', tmp_path / 'leaf0.key')
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
        thread.start()
        rng = random.Random(15)
        candidates = set()
        for version in (ipaddress.IPv4Address, ipaddress.IPv6Address):
            width = 32 if version is ipaddress.IPv4Address else 128
            for network in version._constants._private_networks:
                for number in (int(network.network_address) - 1, int(network.network_address),
                               int(network.broadcast_address), int(network.broadcast_address) + 1):
                    if 0 <= number < 2**width:
                        candidates.add(version(number))
            candidates.update(version(rng.getrandbits(width)) for _ in range(400))
        candidates.update(ipaddress.ip_address(ip) for ip in ('fec0::', 'fec0::1', 'feff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'))
        addresses = [{'address': str(ip), 'public': ip.is_global and not ip.is_multicast and not ip.is_reserved
            and not getattr(ip, 'is_site_local', False)
            and not any(ip.version == net.version and ip in net for net in TRANSITION_NETWORKS)} for ip in candidates]
        fixture = tmp_path / 'image-contract.json'
        fixture.write_text(json.dumps({'host': imap_server['host'], 'port': server.server_port,
                                     'png': list(PNG), 'addresses': addresses,
                                     'database': rust_test_database_url(), 'message': path.split('/')[-3],
                                     'account': config['id'], 'cookie': 'lumen_session=' + owner.cookies.get('lumen_session')}))
        fixture.chmod(0o600)
        try:
            result = subprocess.run(['cargo', 'test', '--locked', '--manifest-path', 'rust/Cargo.toml',
                '--lib', 'inbox_images::tests::tls_contract', '--', '--ignored', '--exact'],
                cwd=Path(__file__).resolve().parents[1], env={**os.environ, 'LUMEN_RUST_TEST_FIXTURE': str(fixture)},
                capture_output=True, text=True, timeout=180)
            assert result.returncode == 0, result.stdout + result.stderr
            assert '1 passed' in result.stdout
            assert owner.cookies.get('lumen_session') not in result.stdout + result.stderr
            assert len(requests) == 5
            for headers in requests:
                headers = {key.lower(): value for key, value in headers.items()}
                assert not {'authorization', 'cookie', 'referer'} & headers.keys()
                assert headers['accept-encoding'] == 'identity'
        finally:
            fixture.unlink(missing_ok=True)
            server.shutdown()
            thread.join(timeout=2)
