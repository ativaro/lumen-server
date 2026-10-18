#!/usr/bin/env python3
"""Explicit source-reviewed Desktop/real-server TLS-CAS slice; never auto-run."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
BASE = '8a3a679d76e78c4f1aa9016648d33f41779a6579'
DESKTOP = '2fdaf1750d850f8aa46d2340fb8db1a3f2792b3d'
BROKER_SHA = '5b0a36212ab4b76b75c9c6a2c743c4ebb16754ec42d66dfb0342e1c53ad1549e'
MODULES = {
    'vault_sync.py': '7799ae866afb5bbdada3a0c81d1ec86518007bffcfcce84ed663279a2bc773aa',
    'lumen_connect.py': '4d1f8cbdc0aed7300ff784dad5e3aedfc80cfdb70ad8cdfef7f73f8dacf0509b',
    'backup_setup.py': '496bf39d0c7d4d1113d2e460ce3da07bdf320a662f7226f29694a516d40b51f6',
    'lumen_i18n.py': '62c338b95385b4a6a0bd3d69e1a3d946ae04000976f8b4013ba8369e2375abe9',
    'sync_identity.py': '2b0d165458750d39025200840d26f7f811fa6957192be1707360fdc1870b223d',
}
ADDITIONS = {'scripts/check_vault_joined_isolated.py', 'tests/qualify_vault_joined_transport.py',
             'tests/fixtures/q10_restored_vaults.json'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def owned_inner(args):
    for key, maximum in [(resource.RLIMIT_AS, 2 * 1024**3), (resource.RLIMIT_CPU, 120),
                         (resource.RLIMIT_FSIZE, 64 * 1024**2), (resource.RLIMIT_CORE, 0)]:
        resource.setrlimit(key, (maximum, maximum))
    os.umask(0o077)
    run = Path('/qualification/run')
    assert not Path('/home/user/.ssh').exists()
    namespaces = {key: os.readlink('/proc/self/ns/' + key) for key in ('net', 'pid', 'ipc', 'uts')}
    assert all(value != json.loads(args.host_namespaces)[key] for key, value in namespaces.items())
    for name in ('home', 'tmp', 'socket', 'config', 'data', 'cache', 'state'):
        (run / name).mkdir(mode=0o700)
    spec = importlib.util.spec_from_file_location('prior', REPO / 'scripts/check_vault_isolated.py')
    prior = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prior)
    env = prior.clean_environment(run)
    env.update(QT_QPA_PLATFORM='offscreen', LUMEN_LANGUAGE='en',
               DBUS_SESSION_BUS_ADDRESS='unix:path=/qualification/no-bus',
               DBUS_SYSTEM_BUS_ADDRESS='unix:path=/qualification/no-system-bus')
    os.environ.clear()
    os.environ.update(env)
    tempfile.tempdir = None
    from psycopg.conninfo import make_conninfo
    import psycopg
    data, sock = run / 'db', run / 'socket'
    def pg(*command):
        subprocess.run(command, env=dict(os.environ), check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started = False
    try:
        pg('/usr/bin/initdb', '-D', str(data), '--auth=trust', '--no-locale', '-E', 'UTF8')
        pg('/usr/bin/pg_ctl', '-D', str(data), '-l', str(run / 'pg.log'), '-o',
           f"-k {sock} -h '' -p 16795 -F", '-w', 'start')
        started = True
        with psycopg.connect(dbname='postgres', host=str(sock), port=16795,
                             user=env['USER'], autocommit=True) as db:
            db.execute('CREATE ROLE lumen LOGIN SUPERUSER')
            db.execute('CREATE DATABASE lumen_test OWNER lumen')
        os.environ['LUMEN_DATABASE_URL'] = make_conninfo(dbname='lumen_test', host=str(sock),
                                                       port=16795, user='lumen')
        sys.path.insert(0, str(REPO))
        test_spec = importlib.util.spec_from_file_location('joined_case', REPO / 'tests/qualify_vault_joined_transport.py')
        case = importlib.util.module_from_spec(test_spec)
        test_spec.loader.exec_module(case)
        result = case.run()
        result['namespaces'] = namespaces
        result['host_namespaces'] = json.loads(args.host_namespaces)
        result['postgres_tcp_listen'] = False
        Path('/qualification/evidence/result.json').write_text(json.dumps(result, indent=2) + '\n')
    except Exception as error:
        failure = dict(status='FAIL_CLOSED', error_type=type(error).__name__,
                       phase=getattr(locals().get('case'), 'STAGE', 'private-bootstrap'))
        Path('/qualification/evidence/failure.json').write_text(json.dumps(failure) + '\n')
        raise
    finally:
        if started:
            pg('/usr/bin/pg_ctl', '-D', str(data), '-m', 'immediate', '-w', 'stop')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-pin', required=True)
    parser.add_argument('--desktop-repo', type=Path)
    parser.add_argument('--broker', type=Path)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--scratch', type=Path)
    parser.add_argument('--inside', action='store_true')
    parser.add_argument('--host-namespaces')
    args = parser.parse_args()
    if args.inside:
        owned_inner(args)
        return 0
    def git(*command):
        return subprocess.check_output(['git', '-C', str(REPO), *command], text=True).strip()
    assert git('rev-parse', 'HEAD') == args.expected_pin
    assert not git('status', '--porcelain'), 'Source must be clean and pinned'
    assert set(git('diff', '--name-only', BASE, 'HEAD').splitlines()) == ADDITIONS
    assert sys.prefix != sys.base_prefix, 'Use the existing Server test venv'
    broker = args.broker.resolve(strict=True)
    assert digest(broker.read_bytes()) == BROKER_SHA
    evidence_root = Path('/home/user/.local/state/lumen/vault-qualification-20261018')
    scratch_root = Path('/mnt/data/home/user/Lumen-Vault-Qualification/test-runs')
    assert args.evidence.resolve().is_relative_to(evidence_root)
    assert args.scratch.resolve() == scratch_root and scratch_root.is_dir()
    assert not (REPO / '.env').exists(), 'No operator environment file allowed'
    assert not args.evidence.exists(), 'Fresh evidence directory only; no automatic rerun'
    args.evidence.mkdir(mode=0o700, parents=True)
    venv = Path(sys.prefix).resolve()
    before = {name: digest((REPO / name).read_bytes()) for name in ADDITIONS}
    with tempfile.TemporaryDirectory(prefix='lumen-q10-tls-cas-', dir=args.scratch) as temporary:
        staging = Path(temporary)
        modules = staging / 'desktop'
        modules.mkdir()
        for name, expected in MODULES.items():
            content = subprocess.check_output(['git', '-C', str(args.desktop_repo), 'show', DESKTOP + ':files/' + name])
            assert digest(content) == expected
            (modules / name).write_bytes(content)
        uid, gid = os.getuid(), os.getgid()
        (staging / 'passwd').write_text(f'lumen_qualification:x:{uid}:{gid}::/qualification/run/home:/bin/sh\n')
        (staging / 'group').write_text(f'lumen_qualification:x:{gid}:\n')
        command = ['/usr/bin/bwrap', '--unshare-net', '--unshare-pid', '--unshare-ipc', '--unshare-uts',
                   '--die-with-parent', '--new-session', '--clearenv', '--ro-bind', '/usr', '/usr',
                   '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib', '/lib64',
                   '--dev', '/dev', '--proc', '/proc', '--dir', '/etc', '--ro-bind', str(staging / 'passwd'), '/etc/passwd',
                   '--ro-bind', str(staging / 'group'), '/etc/group', '--ro-bind', str(venv), str(venv),
                   '--ro-bind', str(REPO), str(REPO),
                   '--ro-bind', str(modules), '/qualification/desktop', '--ro-bind', str(broker), '/qualification/broker',
                   '--bind', str(args.evidence.resolve()), '/qualification/evidence']
        if (REPO / '.runtime').exists():
            command.extend(['--tmpfs', str(REPO / '.runtime')])
        for path, size in [('/tmp', 64), ('/run', 64), ('/qualification/run', 256), ('/qualification/storage', 16)]:
            command.extend(['--perms', '0700', '--size', str(size * 1024**2), '--tmpfs', path])
        command.extend(['--chdir', str(REPO), str(Path(sys.executable).absolute()), '-B', str(Path(__file__).resolve()),
                        '--expected-pin', args.expected_pin, '--inside', '--host-namespaces',
                        json.dumps({key: os.readlink('/proc/self/ns/' + key) for key in ('net', 'pid', 'ipc', 'uts')})])
        child = subprocess.Popen(command, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        timed_out = False
        try:
            child.wait(timeout=180)
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=3)
    receipt = dict(status='PASS_D0_TLS_CAS_ONLY' if child.returncode == 0 else 'FAIL_STOPPED',
                   exit=child.returncode, timeout180=timed_out, pin=args.expected_pin,
                   validation_sha256=before, desktop_pin=DESKTOP, desktop_modules=MODULES,
                   broker_sha256=BROKER_SHA, lost_ack_executed=False, mobile_executed=False,
                   sources_unchanged=before == {name: digest((REPO / name).read_bytes()) for name in ADDITIONS})
    (args.evidence / 'supervisor.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps({'status': receipt['status'], 'evidence': str(args.evidence)}))
    return 0 if child.returncode == 0 and receipt['sources_unchanged'] else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        # Never print exception arguments, HTTP data, frames, credentials or keys.
        print(json.dumps({'status': 'FAIL_CLOSED', 'error_type': type(error).__name__}))
        raise SystemExit(1)
