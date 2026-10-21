"""Two fixed offline operations. No shell, installs, remote Git, or inherited credentials."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import selectors
import shutil
import signal
import subprocess
import sys
import time

MAX_OUTPUT = 128 * 1024
PROFILE = 'coding-offline-single-process/1'
READY = b'Lumen coding boundary ready v1\n'
TEST_DONE = b'\n\x1eLumen unittest completion/1 '
MAX_TEST_DONE = 256


def _test_completion(output, returncode):
    # shortcut: same-process Python can forge stdout; isolate an oracle for hostile test integrity.
    parts = output.split(TEST_DONE)
    body, valid, result = parts[0], False, {}
    if len(parts) == 2:
        frame = parts[1]
        if 0 < len(frame) <= MAX_TEST_DONE and frame.startswith(b'{') and frame.endswith(b'\n') and b'\n' not in frame[:-1]:
            try:
                pairs = json.loads(frame, object_pairs_hook=list)
                result = dict(pairs)
                valid = (len(pairs) == 2 and set(result) == {'tests_run', 'successful'}
                         and type(result['tests_run']) is int and type(result['successful']) is bool)
            except (ValueError, TypeError):
                pass
    if valid:
        return body, returncode or int(not (result['tests_run'] > 0 and result['successful'] is True))
    message = b'\nLumen: unittest did not produce a valid completion record.\n'
    return body[:MAX_OUTPUT-len(message)] + message, returncode or 1


def child(operation):
    # Load only trusted boundary code, then close every inherited descriptor.
    spec = importlib.util.spec_from_file_location('coding_sandbox', '/sandbox.py')
    boundary = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boundary)
    for fd in os.listdir('/proc/self/fd'):
        if int(fd) > 2:
            try: os.close(int(fd))
            except OSError: pass
    boundary.restrict('/work', '/usr/bin/python3', 0, network=False)
    C = boundary.C
    seccomp = C.CDLL('libseccomp.so.2')
    seccomp.seccomp_init.argtypes = [C.c_uint32]; seccomp.seccomp_init.restype = C.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint]
    seccomp.seccomp_load.argtypes = [C.c_void_p]
    seccomp.seccomp_release.argtypes = [C.c_void_p]
    policy = seccomp.seccomp_init(0x7FFF0000)
    if not policy: raise RuntimeError('Cannot restrict process creation')
    try:
        for name in ('clone', 'clone3', 'fork', 'vfork', 'setsid', 'setpgid', 'unshare', 'setns', 'mount', 'umount2'):
            number = seccomp.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and seccomp.seccomp_rule_add(policy, 0x50001, number, 0) != 0:
                raise RuntimeError('Cannot restrict process creation')
        if seccomp.seccomp_load(policy) != 0: raise RuntimeError('Cannot restrict process creation')
    finally: seccomp.seccomp_release(policy)
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1024**2, 1024**2))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
    environment = {'PATH':'/usr/bin:/bin', 'LANG':'C.UTF-8', 'HOME':'/work/tmp', 'TMPDIR':'/work/tmp',
                   'GIT_CONFIG_NOSYSTEM':'1', 'GIT_CONFIG_GLOBAL':'/dev/null', 'GIT_TERMINAL_PROMPT':'0'}
    if operation == 'test_python':
        program = ("import sys,unittest,json;sys.path.insert(0,'/work/after');"
                   "suite=unittest.defaultTestLoader.discover('/work/after/tests',top_level_dir='/work/after/tests');"
                   "result=unittest.TextTestRunner().run(suite);"
                   "sys.stderr.flush();print(" + repr(TEST_DONE.decode()) + "+json.dumps(dict(tests_run=result.testsRun,successful=result.wasSuccessful())),flush=True);"
                   "sys.exit(0 if result.testsRun and result.wasSuccessful() else 1)")
        command = ['/usr/bin/python3', '-I', '-B', '-c', program]
    elif operation == 'diff':
        command = ['/usr/bin/git', '--no-pager', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                   '-c', 'core.attributesFile=/dev/null', 'diff', '--no-index', '--no-ext-diff', '--no-textconv',
                   '--no-color', '--', '/work/before', '/work/after']
    else: raise ValueError('Unknown fixed operation')
    os.chdir('/work/after')
    os.write(1, READY)
    os.execve(command[0], command, environment)


def execute(before, after, operation, check, *, timeout=10):
    from fastapi import HTTPException
    from .code_project_storage import encode
    if operation not in ('diff', 'test_python') or not 0 < timeout <= 10:
        raise HTTPException(422, 'Dieses Kommando gehört nicht zum Coding-Umfang.')
    binary = shutil.which('bwrap')
    if not binary or not Path('/usr/bin/python3').is_file() or not Path('/usr/bin/git').is_file():
        raise HTTPException(503, 'Coding-Isolation benötigt Bubblewrap, Python und Git; kein ungeschützter Ersatz.')
    with before.lock, after.lock:
        check()
        fingerprints = [hashlib.sha256(encode(side.snapshot())).hexdigest() for side in (before, after)]
        source = Path(__file__).resolve()
        command = [binary, '--unshare-all', '--unshare-user', '--disable-userns', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                   '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin', '--symlink', 'usr/lib', '/lib',
                   '--symlink', 'usr/lib64' if Path('/usr/lib64').exists() else 'usr/lib', '/lib64',
                   '--proc', '/proc', '--dev', '/dev', '--dir', '/work',
                   '--ro-bind-fd', str(before.fd), '/work/before', '--ro-bind-fd', str(after.fd), '/work/after',
                   '--size', str(16 * 1024**2), '--tmpfs', '/work/tmp', '--symlink', 'work/tmp', '/tmp',
                   '--ro-bind', str(source), '/runner.py', '--ro-bind', str(source.with_name('sandbox.py')), '/sandbox.py',
                   '--remount-ro', '/', '--clearenv', '--', '/usr/bin/python3', '-I', '-B', '/runner.py', '--child', operation]
        started = time.monotonic()
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       env={'PATH':'/usr/bin:/bin', 'LANG':'C.UTF-8'}, pass_fds=(before.fd, after.fd), start_new_session=True)
        except OSError:
            raise HTTPException(503, 'Coding-Isolation nicht verfügbar; kein ungeschützter Ersatz.') from None
        output = bytearray()
        try:
            os.set_blocking(process.stdout.fileno(), False)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    check()
                    if time.monotonic()-started > timeout:
                        raise HTTPException(408, 'Coding-Kommando hat das Zeitlimit erreicht.')
                    for key, _ in selector.select(.05):
                        chunk = os.read(key.fd, 8192)
                        if not chunk: selector.unregister(key.fileobj)
                        else: output.extend(chunk)
                        if len(output) > MAX_OUTPUT:
                            raise HTTPException(413, 'Coding-Kommando überschreitet das Ausgabelimit.')
            try: process.wait(timeout=max(.1, timeout-(time.monotonic()-started)))
            except subprocess.TimeoutExpired: raise HTTPException(408, 'Coding-Kommando hat das Zeitlimit erreicht.') from None
            check()
            if not output.startswith(READY):
                raise HTTPException(503, 'Coding-Isolation konnte nicht sicher starten; kein ungeschützter Ersatz.')
            del output[:len(READY)]
            if fingerprints != [hashlib.sha256(encode(side.snapshot())).hexdigest() for side in (before, after)]:
                raise HTTPException(409, 'Projektdateien während der Prüfung verändert.')
            result_code = process.returncode
            if operation == 'test_python':
                output, result_code = _test_completion(bytes(output), result_code)
            return dict(operation=operation, exit_code=result_code, output=output.decode('utf-8', errors='replace'),
                        output_sha256=hashlib.sha256(output).hexdigest(), before_sha256=fingerprints[0], after_sha256=fingerprints[1],
                        duration_ms=round((time.monotonic()-started)*1000), profile=PROFILE)
        finally:
            if process.poll() is None:
                try: os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError: pass
            process.wait(timeout=5)
            process.stdout.close()


if __name__ == '__main__':
    try:
        if len(sys.argv) != 3 or sys.argv[1] != '--child': raise ValueError('Internal runner only')
        child(sys.argv[2])
    except Exception:
        sys.exit(126)
