#!/usr/bin/env python3
"""Run Vault tests with an owned Unix PostgreSQL and no host network/home access."""
import argparse
import base64
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
DEFAULTS = (
    'tests/qualify_vault_environment.py', 'tests/test_vault_sync.py',
    'tests/test_vault_shared.py', 'tests/test_vault_catalogue.py',
    'tests/qualify_vault_mobile_authorization.py',
)


def clean_environment(run):
    return dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', USER='lumen_qualification',
                HOME=str(run / 'home'), TMPDIR=str(run / 'tmp'),
                XDG_CONFIG_HOME=str(run / 'config'), XDG_DATA_HOME=str(run / 'data'),
                XDG_CACHE_HOME=str(run / 'cache'), XDG_STATE_HOME=str(run / 'state'),
                LUMEN_DATA=str(run / 'server-data'), LUMEN_SOURCE_ROOTS='{}',
                LUMEN_STORAGE_ROOTS='{}', LUMEN_STORAGE_S3_ORIGINS='',
                LUMEN_SERVICE_ORIGINS='', LUMEN_PROVIDER_ORIGINS='',
                LUMEN_ORIGIN='http://testserver', LUMEN_COOKIE_SECURE='false',
                LUMEN_SETUP_TOKEN='synthetic-setup', LUMEN_SECRET_KEY='0' * 64,
                PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')


def assert_no_marker(value, marker):
    raw = value.encode() if isinstance(value, str) else value
    secret = marker.encode()
    if any(part in raw for part in (secret, base64.b64encode(secret), secret.hex().encode())):
        raise AssertionError('Synthetic secret marker leaked')


def isolation_check(host_net, host_pid):
    assert str(Path('/proc/self/ns/net').readlink()) != host_net, 'Host network still visible'
    assert str(Path('/proc/self/ns/pid').readlink()) != host_pid, 'Host processes still visible'
    assert not Path('/home/user/.ssh').exists(), 'Personal home exposed'
    with socket.socket() as probe:
        probe.settimeout(0.2)
        try:
            probe.connect(('198.51.100.1', 443))
        except OSError:
            pass
        else:
            raise AssertionError('External network reachable')
    marker = 'SYNTHETIC-VAULT-QUALIFICATION-MARKER'
    for value in (marker, base64.b64encode(marker.encode()), marker.encode().hex()):
        try:
            assert_no_marker(value, marker)
        except AssertionError:
            continue
        raise AssertionError('Marker self-check did not detect intentional leak')
    assert_no_marker(b'{"entry":"opaque-reference"}', marker)


def inner(args):
    import types
    import resource
    import psycopg
    from psycopg.conninfo import make_conninfo
    import pytest

    run = Path('/qualification/run')
    for limit, maximum in ((resource.RLIMIT_AS, 2 * 1024**3),
                           (resource.RLIMIT_CPU, 180),
                           (resource.RLIMIT_FSIZE, 256 * 1024**2),
                           (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(limit, (maximum, maximum))
    env = clean_environment(run)
    for tool in ('node', 'restic'):
        path = Path('/qualification/tools') / tool
        if path.is_file():
            env['LUMEN_RESTORE_' + tool.upper()] = str(path)
    os.environ.clear()
    os.environ.update(env)
    # argparse may have cached /tmp before the isolated environment was applied.
    tempfile.tempdir = None
    for name in ('home', 'tmp', 'socket'):
        (run / name).mkdir()
    isolation_check(args.host_net, args.host_pid)
    if args.self_check:
        print(json.dumps(dict(isolated_home=True, isolated_network=True, isolated_processes=True, marker_self_check=True)))
        return 0
    data, sock, port = run / 'db', run / 'socket', '16795'

    def pg(*command):
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, env=env)
        if result.returncode:
            raise RuntimeError('Synthetic PostgreSQL command failed: ' + result.stderr[-1000:])

    pg('/usr/bin/initdb', '-D', str(data), '--auth=trust', '--no-locale', '-E', 'UTF8')
    started = False
    try:
        pg('/usr/bin/pg_ctl', '-D', str(data), '-l', str(run / 'postgres.log'),
           '-o', f"-k {sock} -h '' -p {port} -F", '-w', 'start')
        started = True
        with psycopg.connect(dbname='postgres', host=str(sock), port=port,
                             user=env['USER'], autocommit=True) as db:
            db.execute('CREATE ROLE lumen LOGIN SUPERUSER')
            db.execute('CREATE DATABASE lumen_test OWNER lumen')
        os.environ['LUMEN_DATABASE_URL'] = make_conninfo(dbname='lumen_test', host=str(sock), port=port, user='lumen')
        sys.path.insert(0, str(REPO))
        os.chdir(REPO)
        plugin = types.ModuleType('vault_owned_fixtures')
        plugin.__file__ = str(REPO / 'tests/conftest.py')
        # Existing fixtures, with no read of an operator's .runtime/dev.env.
        with patch('dotenv.dotenv_values', return_value=dict(
                LUMEN_DB_PASSWORD='synthetic', LUMEN_SETUP_TOKEN='synthetic-setup', LUMEN_SECRET_KEY='0' * 64)):
            exec(compile(Path(plugin.__file__).read_text(), plugin.__file__, 'exec'), plugin.__dict__)
        code = int(pytest.main(['--noconftest', '-p', 'no:cacheprovider',
                               '--basetemp', str(run / 'pytest'), *args.tests], plugins=[plugin]))
        print(json.dumps(dict(owned_cluster=True, tcp_listen=False, isolated_network=True, test_exit_code=code)))
        return code
    finally:
        if started:
            pg('/usr/bin/pg_ctl', '-D', str(data), '-m', 'immediate', '-w', 'stop')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scratch', type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument('--self-check', action='store_true')
    parser.add_argument('--node', type=Path, help='Read-only Node binary for the synthetic restore drill')
    parser.add_argument('--restic', type=Path, help='Read-only Restic binary for the synthetic restore drill')
    parser.add_argument('--web-dependencies', type=Path, help='Read-only existing web node_modules for the restore drill')
    parser.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--host-net', help=argparse.SUPPRESS)
    parser.add_argument('--host-pid', help=argparse.SUPPRESS)
    parser.add_argument('tests', nargs='*', default=list(DEFAULTS))
    args = parser.parse_args()
    if args.inside:
        return inner(args)
    if not sys.platform.startswith('linux'):
        parser.error('Linux bubblewrap and PostgreSQL tools required')
    python = Path(sys.executable).absolute()
    venv = Path(sys.prefix).resolve()
    if sys.prefix == sys.base_prefix:
        parser.error('Run with the existing Lumen test virtualenv Python')
    host_net = str(Path('/proc/self/ns/net').readlink())
    host_pid = str(Path('/proc/self/ns/pid').readlink())
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
    with tempfile.TemporaryDirectory(prefix='lumen-vault-qualification-', dir=args.scratch) as directory:
        run = Path(directory)
        (run / 'passwd').write_text(f'lumen_qualification:x:{os.getuid()}:{os.getgid()}::/qualification/run/home:/bin/sh\n')
        (run / 'group').write_text(f'lumen_qualification:x:{os.getgid()}:\n')
        command = ['bwrap', '--unshare-net', '--unshare-pid', '--unshare-ipc', '--unshare-uts',
                   '--die-with-parent', '--new-session',
                   '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',
                   '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
                   '--dev', '/dev', '--proc', '/proc',
                   '--size', str(64 * 1024**2), '--tmpfs', '/tmp',
                   '--size', str(64 * 1024**2), '--tmpfs', '/run',
                   '--dir', '/etc', '--ro-bind', str(run / 'passwd'), '/etc/passwd',
                   '--ro-bind', str(run / 'group'), '/etc/group',
                   '--ro-bind', str(venv), str(venv), '--ro-bind', str(REPO), str(REPO)]
        if (REPO / '.runtime').is_dir():
            command.extend(['--tmpfs', str(REPO / '.runtime')])
        for name in ('node', 'restic'):
            source = getattr(args, name)
            if source:
                source = source.resolve(strict=True)
                if not source.is_file() or not os.access(source, os.X_OK):
                    parser.error(name + ' must be an existing executable file')
                command.extend(['--ro-bind', str(source), '/qualification/tools/' + name])
        if args.web_dependencies:
            modules = args.web_dependencies.resolve(strict=True)
            if not modules.is_dir() or not (modules / 'kdbxweb/package.json').is_file():
                parser.error('Expected existing web node_modules')
            command.extend(['--ro-bind', str(modules), str(modules)])
        command.extend(['--perms', '0700', '--size', str(1024**3), '--tmpfs', '/qualification/run', '--chdir', str(REPO),
                        str(python), '-B', str(Path(__file__).resolve()),
                        '--inside', '--host-net', host_net, '--host-pid', host_pid])
        if args.self_check:
            command.append('--self-check')
        return subprocess.run([*command, '--', *args.tests], env=env, timeout=600).returncode


if __name__ == '__main__':
    raise SystemExit(main())
