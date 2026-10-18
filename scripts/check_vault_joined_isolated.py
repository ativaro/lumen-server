#!/usr/bin/env python3
"""Explicit source-reviewed Desktop/real-server TLS-CAS slice; never auto-run."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import re
import traceback
import signal
import select
import shlex
import time
import tarfile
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
             'tests/fixtures/q10_restored_vaults.json', 'tests/qualify_vault_joined_lost_ack.py',
             'tests/qualify_vault_mobile_read.py', 'tests/vault_e3_connect.py'}


def digest(data):
    return hashlib.sha256(data).hexdigest()



def failure_record(error, phase, diagnostics):
    """Allowlisted metadata only: never error text, source text, locals or raw fields."""
    phases = {'fixture-and-isolation', 'TLS-server-start', 'TLS-negatives',
              'Desktop-restore-readback', 'D0-publish', 'D0-peer-readback',
              'lost-ack', 'CAS-conflict', 'negative-controls', 'return-adopt', 'private-bootstrap'}
    names = {'owned_inner', 'main', 'run', 'native', 'process', 'broker', 'pg',
             'certificate_files', '__call__', 'bounded_receive', 'bounded_send', 'digest', 'complete', 'collect', 'state', 'summary'}
    files = {str(REPO / 'scripts/check_vault_joined_isolated.py'): 'launcher',
             str(REPO / 'tests/qualify_vault_joined_transport.py'): 'case',
             str(REPO / 'tests/qualify_vault_joined_lost_ack.py'): 'lost-ack-case'}
    def number(value):
        return value if type(value) is int and -(2**63) <= value < 2**63 else None
    def checksum(value):
        return value if type(value) is str and re.fullmatch('[0-9a-f]{64}', value) else None
    def rows(value):
        return value[:40] if type(value) is list else []
    frames = [dict(file_id=files.get(frame.filename, 'external'),
                   function=frame.name if frame.name in names and frame.filename in files else 'external',
                   line=number(frame.lineno))
              for frame in traceback.extract_tb(error.__traceback__, limit=-12)]
    http = []
    for row in rows(diagnostics.get('http')):
        if type(row) is not dict:
            continue
        path = row.get('path')
        allowed_path = type(path) is str and (path in ('/bridge/me', '/bridge/vault') or
                       re.fullmatch(r'/bridge/vault/[0-9a-f-]{36}(/content)?', path))
        http.append(dict(method=row.get('method') if row.get('method') in ('GET', 'POST') else 'other',
                         path=path if allowed_path else 'other', status=number(row.get('status')),
                         input_bytes=number(row.get('input_bytes')), output_bytes=number(row.get('output_bytes')),
                         input_sha256=checksum(row.get('input_sha256'))))
    native = []
    for row in rows(diagnostics.get('native')):
        if type(row) is not dict:
            continue
        native.append(dict(operation=row.get('operation') if row.get('operation') in ('info', 'upload', 'download', 'auto-enable', 'auto-poll', 'auto-status') else 'other',
                           peer=row.get('peer') if type(row.get('peer')) is int and row.get('peer') in (0, 1) else None,
                           child_returncode=number(row.get('child_returncode')),
                           stdout_bytes=number(row.get('stdout_bytes')), stdout_sha256=checksum(row.get('stdout_sha256')),
                           stderr_bytes=number(row.get('stderr_bytes')), stderr_sha256=checksum(row.get('stderr_sha256')),
                           error_class=row.get('error_class') if row.get('error_class') in ('empty', 'IncompleteRead', 'other') else None))
    error_name = type(error).__name__
    safe_errors = {'AssertionError', 'CalledProcessError', 'TimeoutExpired', 'RuntimeError', 'ValueError',
                   'OSError', 'ImportError', 'ModuleNotFoundError', 'SSLCertVerificationError'}
    return dict(status='FAIL_CLOSED', error_type=error_name if error_name in safe_errors else 'OtherError',
                phase=phase if phase in phases else 'unknown', traceback=frames,
                http_count=len(http), http=http, native=native,
                ca_public_sha256=checksum(diagnostics.get('ca_public_sha256')),
                leaf_chain_sha256=checksum(diagnostics.get('leaf_chain_sha256')))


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
        case_path = 'tests/qualify_vault_mobile_read.py' if args.slice == 'mobile-read' else 'tests/qualify_vault_joined_transport.py'
        test_spec = importlib.util.spec_from_file_location('joined_case', REPO / case_path)
        case = importlib.util.module_from_spec(test_spec)
        test_spec.loader.exec_module(case)
        result = case.run(args.nonce, args.expected_pin) if args.slice == 'mobile-read' else case.run(args.slice)
        result['namespaces'] = namespaces
        result['host_namespaces'] = json.loads(args.host_namespaces)
        result['postgres_tcp_listen'] = False
        Path('/qualification/evidence/result.json').write_text(json.dumps(result, indent=2) + '\n')
    except Exception as error:
        case = locals().get('case')
        failure = failure_record(error, getattr(case, 'STAGE', 'private-bootstrap'),
                                 getattr(case, 'DIAGNOSTICS', {}))
        Path('/qualification/evidence/failure.json').write_text(json.dumps(failure) + '\n')
        raise
    finally:
        if started:
            pg('/usr/bin/pg_ctl', '-D', str(data), '-m', 'immediate', '-w', 'stop')



def mobile_client(args, child, transport):
    """Private bootstrap pipe -> reviewed own Mac runner; retain before device cleanup."""
    started = time.monotonic()
    client = None
    ssh = ['ssh', '-F', '/dev/null', '-i', '/home/user/.ssh/id_build-mac_agent', '-o', 'IdentitiesOnly=yes',
           '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ExitOnForwardFailure=yes', '-o', 'ForwardAgent=no', '-o', 'ControlMaster=no']
    remote = ['python3', args.mobile_release + '/run-e3-read.py', '--expected-mobile-pin', args.mobile_pin,
              '--expected-server-pin', args.expected_pin]
    receipt = None
    try:
        wire = b''
        while not wire.endswith(b'\n'):
            assert select.select([child.stdout], [], [], max(0, 30 - (time.monotonic() - started)))[0]
            chunk = os.read(child.stdout.fileno(), 16385 - len(wire))
            assert chunk
            wire += chunk
            assert len(wire) <= 16384
        value = json.loads(wire)
        assert value['nonce'] == args.nonce and value['server_pin'] == args.expected_pin
        command = ssh + ['-R', '127.0.0.1:47443:' + str(transport / 'connect.sock'),
                         'user@192.168.111.7', shlex.join(remote + ['--execute'])]
        with tempfile.TemporaryFile() as output:
            def output_limit(): resource.setrlimit(resource.RLIMIT_FSIZE, (65536, 65536))
            client = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL, preexec_fn=output_limit)
            client.communicate(wire, timeout=max(1, 170 - (time.monotonic() - started)))
            output.seek(0); raw = output.read(65537)
        assert len(raw) <= 65536
        receipt = json.loads(raw)
        assert set(receipt) == {'status', 'archive_sha256', 'created_uuid'}
        assert receipt['status'] in ('NATIVE_READ_PASS', 'FAIL_RETAINED')
        assert re.fullmatch('[0-9a-f]{64}', receipt['archive_sha256'])
        ok = client.returncode == 0 and receipt['status'] == 'NATIVE_READ_PASS'
        child.stdin.write(b'DONE\n' if ok else b'FAIL\n'); child.stdin.flush(); child.stdin.close()
        child.wait(timeout=max(1, 180 - (time.monotonic() - started)))
    finally:
        if client is not None and client.poll() is None:
            client.terminate()
            try: client.wait(timeout=3)
            except subprocess.TimeoutExpired: client.kill(); client.wait(timeout=2)
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL); child.wait(timeout=3)
        # Device deletion is forbidden unless the complete evidence archive is verified locally.
        if receipt is not None:
            archive = args.evidence / 'mobile-evidence.tar.gz'
            def archive_limit(): resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024**2, 32 * 1024**2))
            subprocess.run(['scp', '-q', '-F', '/dev/null', '-i', '/home/user/.ssh/id_build-mac_agent', '-o', 'IdentitiesOnly=yes',
                            '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ExitOnForwardFailure=yes',
                            '-o', 'ForwardAgent=no', '-o', 'ControlMaster=no',
                            'user@192.168.111.7:' + args.mobile_release + '/e3-evidence.tar.gz', str(archive)],
                           check=True, timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=archive_limit)
            assert archive.stat().st_size <= 32 * 1024**2 and digest(archive.read_bytes()) == receipt['archive_sha256']
            with tarfile.open(archive) as source:
                members = source.getmembers()
                assert len(members) <= 5000 and len({m.name for m in members}) == len(members)
                assert sum(m.size for m in members) <= 64 * 1024**2
                assert all(m.isfile() and not Path(m.name).is_absolute() and '..' not in Path(m.name).parts for m in members)
                manifest = json.load(source.extractfile('e3-evidence-manifest.json'))
                assert set(manifest) == {m.name for m in members} - {'e3-evidence-manifest.json'}
                for name, expected in manifest.items():
                    data = source.extractfile(name).read(expected['size'] + 1)
                    assert len(data) == expected['size'] and digest(data) == expected['sha256']
            (args.evidence / 'mobile-client-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
            if receipt['created_uuid']:
                cleanup = remote + ['--cleanup', '--retained-archive-sha256', receipt['archive_sha256']]
                result = subprocess.check_output(ssh + ['user@192.168.111.7', shlex.join(cleanup)], timeout=45)
                cleaned = json.loads(result)
                assert cleaned['status'] == 'OWN_DEVICE_DELETED' and cleaned['uuid'] == receipt['created_uuid']
                (args.evidence / 'mobile-cleanup.json').write_text(json.dumps(cleaned, indent=2) + '\n')
    assert client.returncode == 0 and receipt['status'] == 'NATIVE_READ_PASS' and child.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-pin', required=True)
    parser.add_argument('--desktop-repo', type=Path)
    parser.add_argument('--broker', type=Path)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--scratch', type=Path)
    parser.add_argument('--slice', choices=('d0-cas', 'lost-ack', 'mobile-read'), default='d0-cas')
    parser.add_argument('--mobile-release')
    parser.add_argument('--mobile-pin')
    parser.add_argument('--nonce')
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
    mobile = args.slice == 'mobile-read'
    broker = None if mobile else args.broker.resolve(strict=True)
    if not mobile: assert digest(broker.read_bytes()) == BROKER_SHA
    if mobile:
        assert re.fullmatch('[0-9a-f]{12}', args.nonce or '')
        assert re.fullmatch('[0-9a-f]{40}', args.mobile_pin or '')
        assert args.mobile_release == '/Users/user/Developer/LumenMobile-releases/20261019-vault-e3-read-' + args.nonce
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
        for name, expected in ([] if mobile else MODULES.items()):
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
                   '--ro-bind', str(modules), '/qualification/desktop',
                   '--bind', str(args.evidence.resolve()), '/qualification/evidence']
        if not mobile:
            command.extend(['--ro-bind', str(broker), '/qualification/broker'])
        else:
            transport = staging / 'transport'; transport.mkdir(mode=0o700)
            command.extend(['--bind', str(transport), '/qualification/transport'])
        if (REPO / '.runtime').exists():
            command.extend(['--tmpfs', str(REPO / '.runtime')])
        for path, size in [('/tmp', 64), ('/run', 64), ('/qualification/run', 256), ('/qualification/storage', 16)]:
            command.extend(['--perms', '0700', '--size', str(size * 1024**2), '--tmpfs', path])
        command.extend(['--chdir', str(REPO), str(Path(sys.executable).absolute()), '-B', str(Path(__file__).resolve()),
                        '--expected-pin', args.expected_pin, '--slice', args.slice, '--inside', '--host-namespaces',
                        json.dumps({key: os.readlink('/proc/self/ns/' + key) for key in ('net', 'pid', 'ipc', 'uts')})])
        if mobile: command.extend(['--nonce', args.nonce])
        child = subprocess.Popen(command, env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                                 stdin=subprocess.PIPE if mobile else None,
                                 stdout=subprocess.PIPE if mobile else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        timed_out = False
        try:
            if mobile:
                mobile_client(args, child, transport)
            else:
                child.wait(timeout=180)
        except subprocess.TimeoutExpired:
            timed_out = True
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=3)
    success = 'PASS_MOBILE_TLS_READ_ONLY' if mobile else ('PASS_LOST_ACK_LINUX_ONLY' if args.slice == 'lost-ack' else 'PASS_D0_TLS_CAS_ONLY')
    receipt = dict(status=success if child.returncode == 0 else 'FAIL_STOPPED',
                   exit=child.returncode, timeout180=timed_out, pin=args.expected_pin,
                   validation_sha256=before, desktop_pin=None if mobile else DESKTOP, desktop_modules={} if mobile else MODULES,
                   broker_sha256=None if mobile else BROKER_SHA, slice=args.slice,
                   lost_ack_executed=args.slice == 'lost-ack' and child.returncode == 0, mobile_executed=mobile and child.returncode == 0,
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
