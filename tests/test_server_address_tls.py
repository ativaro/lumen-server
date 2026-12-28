"""Caddy talks only to the disposable API. Neither DNS nor an external CA is used."""
import os
import signal
import socket
import ssl
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from database import connection
from test_rust_api import rust_server as rust_server
from test_rust_service_origins import administrator
from test_server_address_admin import post

ROOT = Path(__file__).parents[1] / 'deploy'
ASK = '/api/internal/server-addresses/certificate'
IP = '/api/internal/server-addresses/ip'
IMAGE = os.getenv('LUMEN_CADDY_TEST_IMAGE')


def test_only_listed_https_hosts_may_receive_certificates(isolated_database, rust_server):
    rust_server.rust_env.update(LUMEN_CODE_PREVIEW_ORIGIN='https://preview.invalid')
    rust_server.rust_restart()
    assert rust_server.get(IP).text == ''
    with connection() as db:
        for address in ('https://home.invalid:8443', 'http://plain.invalid', 'https://192.0.2.22:8443',
                        'https://preview.invalid', 'https://window.preview.invalid'):
            db.execute('INSERT INTO server_addresses(address) VALUES (%s)', (address,))
    for domain in ('home.invalid', '192.0.2.22'):
        assert rust_server.get(ASK, params={'domain': domain}).status_code == 204
    for domain in ('', '*', 'home.invalid:8443', 'x.home.invalid', 'wrong.invalid', 'plain.invalid',
                   'preview.invalid', 'window.preview.invalid', '192.0.2.23', 'home.invalid/path'):
        assert rust_server.get(ASK, params={'domain': domain}).status_code == 403
    assert rust_server.get(IP).text == '192.0.2.22'
    with connection() as db:
        db.execute("DELETE FROM server_addresses WHERE address='https://192.0.2.22:8443'")
        db.execute("INSERT INTO server_addresses(address,main) VALUES ('https://[2001:db8::1]',true)")
    assert rust_server.get(IP).text == '2001:db8::1'
    assert rust_server.get(ASK, params={'domain': '2001:db8::1'}).status_code == 204


@pytest.mark.skipif(not IMAGE, reason='Requires a local Caddy image')
@pytest.mark.parametrize('install', ['192.0.2.10', 'home.invalid'])
def test_packaged_tls_with_and_without_api(isolated_database, rust_server, tmp_path, install):
    with socket.socket() as free:
        free.bind(('127.0.0.1', 0))
        port = free.getsockname()[1]
    name, extra = 'second.invalid', '192.0.2.22'
    origin = f'https://{install}:{port}'
    admin, _ = administrator()
    rust_server.rust_env.update(LUMEN_ORIGIN=origin)
    rust_server.rust_restart()
    config = tmp_path / 'Caddyfile'
    config.write_text((ROOT / 'Caddyfile').read_text().replace(' admin off', ' admin off\n default_bind 127.0.0.1'))
    default = tmp_path / 'lumen-global.caddy'
    mounts = []
    if install != 'home.invalid':
        default.write_text('default_sni ' + install + '\n')
        mounts = ['-v', f'{default}:/config/lumen-global.caddy:ro']
    upstream = rust_server.base_url.netloc.decode()
    # Carry the same disposable CA across restarts, just as an installed browser would.
    data = tmp_path / 'data'
    data.mkdir()
    root = data / 'caddy/pki/authorities/local/root.crt'

    @contextmanager
    def gateway(trust=None, expected=install):
        cid = subprocess.check_output([
            'docker', 'run', '-d', '--restart', 'unless-stopped', '--pull=never', '--network', 'host', '--tmpfs', '/config',
            '--user', f'{os.getuid()}:{os.getgid()}', '-v', f'{data}:/data',
            '-v', f'{config}:/etc/caddy/Caddyfile:ro', *mounts,
            '-v', f'{ROOT}/web-entrypoint.sh:/opt/lumen-web:ro', '-e', 'LUMEN_ORIGIN=' + origin,
            '-e', 'LUMEN_API_UPSTREAM=' + upstream, '--entrypoint', 'sh', IMAGE,
            '/opt/lumen-web', 'run', '--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile',
        ], text=True, timeout=20).strip()
        try:
            end = time.monotonic() + 12
            while True:
                try:
                    if trust is None:
                        trust = ssl.create_default_context(cafile=root)
                    ca = get(expected, '/lumen-server-ca.crt', trust)
                    if 'BEGIN CERTIFICATE' in ca:
                        break
                except ssl.SSLCertVerificationError:
                    raise
                except OSError as error:
                    if time.monotonic() >= end:
                        raise AssertionError(f'Caddy did not serve {expected} over TLS') from error
                assert time.monotonic() < end, 'local Caddy did not become ready'
                time.sleep(.1)
            yield trust
        finally:
            subprocess.run(['docker', 'rm', '-f', cid], check=True, capture_output=True, timeout=15)

    def get(host, path, context):
        with socket.create_connection(('127.0.0.1', port), timeout=6) as raw, context.wrap_socket(raw, server_hostname=host) as tls:
            tls.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n'.encode())
            return tls.makefile('rb').read().decode()

    with gateway() as trust:
        assert '200 OK' in get(install, '/api/status', trust)
        with connection() as db:
            for host in (name, extra):
                db.execute('INSERT INTO server_addresses(address) VALUES (%s)', (f'https://{host}:{port}',))
        assert '200 OK' in get(name, '/api/status', trust)
        assert '404 Not Found' in get(name, IP, trust)
        with pytest.raises(ssl.SSLError):
            get('unknown.invalid', '/', ssl._create_unverified_context())
    with gateway(trust):
        # Even a leftover IP entry from before a change of installation cannot displace it.
        assert '200 OK' in get(install, '/api/status', trust)
        if install == 'home.invalid':
            assert '200 OK' in get(extra, '/api/status', trust)
        else:
            assert rust_server.get(ASK, params={'domain': extra}).status_code == 403
    if install != 'home.invalid':
        moved = f'https://192.0.2.33:{port}'
        assert post(rust_server, admin, 'main', moved, moved).status_code == 200
        assert rust_server.get(IP).text == '192.0.2.33'
        with gateway(trust, '192.0.2.33'):
            assert '200 OK' in get('192.0.2.33', '/api/status', trust)
            with pytest.raises(ssl.SSLCertVerificationError):
                get(install, '/api/status', trust)
        assert post(rust_server, admin, 'main', origin, origin).status_code == 200
        assert rust_server.get(IP).text == ''
        with gateway(trust):
            assert '200 OK' in get(install, '/api/status', trust)
            with pytest.raises(ssl.SSLCertVerificationError):
                get('192.0.2.33', '/api/status', trust)
    rust_server.rust_stop()
    late = extra if install == 'home.invalid' else name
    with gateway(trust):
        assert '200 OK' in get(install, '/lumen-server-ca.crt', trust)
        with pytest.raises(OSError):
            get(late, '/lumen-server-ca.crt', trust)
        # As after a reboot: the API answers last, and the other addresses follow by themselves.
        rust_server.rust_restart(signal.SIGTERM)
        end = time.monotonic() + 20
        while True:
            try:
                assert '200 OK' in get(late, '/api/status', trust)
                break
            except OSError:
                assert time.monotonic() < end, late + ' is not served after the API came back'
                time.sleep(.2)
        assert '200 OK' in get(install, '/api/status', trust)
