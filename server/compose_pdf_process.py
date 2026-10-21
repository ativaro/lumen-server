"""Private bounded PDF child using the existing offline Landlock/seccomp boundary."""
import ctypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import resource
import signal
import stat
import subprocess
import sys
import tempfile
import time

MAX_FILE = 50 * 1024**2
MAX_OUTPUT = 64 * 1024**2
MAX_JSON = 4 * 1024**2
PROFILE = 'compose-pdf-offline/1'


def _limit(kind, maximum):
    soft, hard = resource.getrlimit(kind)
    value = min([maximum] + [bound for bound in (soft, hard) if bound != resource.RLIM_INFINITY])
    resource.setrlimit(kind, (value, value))


def _single_process():
    """Reuse the coding boundary's fixed-process seccomp policy for PDF parsing."""
    seccomp = ctypes.CDLL('libseccomp.so.2')
    seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
    seccomp.seccomp_init.restype = ctypes.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
    seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
    policy = seccomp.seccomp_init(0x7FFF0000)
    if not policy:
        raise RuntimeError('PDF-Prozesserzeugung kann nicht gesperrt werden.')
    try:
        for name in ('clone', 'clone3', 'fork', 'vfork', 'setsid', 'setpgid', 'unshare', 'setns', 'mount', 'umount2'):
            number = seccomp.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and seccomp.seccomp_rule_add(policy, 0x50001, number, 0) != 0:
                raise RuntimeError('PDF-Prozesserzeugung kann nicht gesperrt werden.')
        if seccomp.seccomp_load(policy) != 0:
            raise RuntimeError('PDF-Prozesserzeugung kann nicht gesperrt werden.')
    finally:
        seccomp.seccomp_release(policy)


def child():
    """Only trusted bootstrap executes before the process boundary is installed."""
    from .sandbox import restrict

    try:
        root, parent = Path(sys.argv[1]), int(sys.argv[2])
        if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != parent:
            raise RuntimeError('PDF-Elternprozess nicht mehr vorhanden.')
        source, work = root / 'source.pdf', root / 'work'
        package = Path(__file__).with_name('compose_pdf_core')
        # Import trusted Python/Qt libraries before restricting directory discovery,
        # then require one thread so no pre-existing thread escapes Landlock.
        for module in package.glob('*.py'):
            importlib.import_module('server.compose_pdf_core.' + module.stem)
        from .compose_pdf_core.workflow import inspect, write
        if len(list(Path('/proc/self/task').iterdir())) != 1:
            raise RuntimeError('PDF-Isolation benötigt einen einzelnen Startthread.')
        restrict(str(work), sys.executable, 0, network=False,
                 read_only=[str(source), str(Path(__file__).with_name('__init__.py')),
                            *map(str, package.glob('*.py'))])
        _single_process()
        _limit(resource.RLIMIT_AS, 1536 * 1024**2)
        _limit(resource.RLIMIT_CPU, 90)
        _limit(resource.RLIMIT_FSIZE, MAX_OUTPUT)
        _limit(resource.RLIMIT_NOFILE, 128)
        os.chdir(work)
        request = sys.stdin.buffer.read(MAX_JSON + 1)
        if len(request) > MAX_JSON:
            raise ValueError('PDF-Auftrag zu groß.')
        request = json.loads(request)
        if request == {'action': 'inspect'}:
            result = inspect(source)
        elif isinstance(request, dict) and set(request) == {'action', 'manifest', 'translations'} and request['action'] == 'write':
            manifest = {**request['manifest'], 'path': str(source)}
            result = write(manifest, request['translations'], work / 'result.pdf')
        else:
            raise ValueError('Ungültiger PDF-Auftrag.')
        result.pop('path', None)
        raw = json.dumps(result, ensure_ascii=False).encode()
        if len(raw) > MAX_JSON:
            raise ValueError('PDF-Ergebnis zu groß.')
        sys.stdout.buffer.write(raw)
    except Exception as error:
        print(str(error)[:600], file=sys.stderr)
        sys.exit(1)


def run(action, source, scratch, check, *, manifest=None, translations=None, timeout=180):
    """Return a manifest or new PDF bytes; source and external files remain untouched."""
    if action not in ('inspect', 'write') or not 0 < timeout <= 180:
        raise ValueError('Ungültiger PDF-Auftrag.')
    scratch = Path(scratch)
    info = scratch.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError('PDF-Verarbeitung benötigt ein privates temporäres Speicherverzeichnis.')
    request = {'action': action}
    if action == 'write':
        if not isinstance(manifest, dict) or 'path' in manifest:
            raise ValueError('Ungültiges PDF-Manifest.')
        request.update(manifest=manifest, translations=translations)
    raw = json.dumps(request, ensure_ascii=False).encode()
    if len(raw) > MAX_JSON:
        raise ValueError('PDF-Auftrag zu groß.')
    check()
    with tempfile.TemporaryDirectory(prefix='lumen-compose-pdf-', dir=scratch) as name:
        root = Path(name)
        work = root / 'work'
        work.mkdir(mode=0o700)
        copied = root / 'source.pdf'
        digest = hashlib.sha256()
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as original, copied.open('xb') as output:
            before = os.fstat(original.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_FILE:
                raise ValueError('PDF benötigt eine reguläre Datei mit höchstens 50 MiB.')
            total = 0
            while chunk := original.read(1024**2):
                check()
                total += len(chunk)
                if total > MAX_FILE:
                    raise ValueError('PDF ist größer als 50 MiB.')
                output.write(chunk)
                digest.update(chunk)
            after = os.fstat(original.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('PDF-Quelle wurde während des Lesens verändert.')
        copied.chmod(0o400)
        (work / 'fonts.conf').write_text('<fontconfig><dir>/usr/share/fonts</dir><cachedir>' + str(work / 'font-cache') + '</cachedir></fontconfig>')
        environment = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', HOME=str(work), TMPDIR=str(work),
                           XDG_CACHE_HOME=str(work), QT_QPA_PLATFORM='offscreen',
                           FONTCONFIG_FILE=str(work / 'fonts.conf'), FONTCONFIG_PATH=str(work))
        bootstrap = 'import sys;sys.path.insert(0,' + repr(str(Path(__file__).resolve().parents[1])) + ');from server.compose_pdf_process import child;child()'
        command = [sys.executable, '-I', '-B', '-c', bootstrap, str(root), str(os.getpid())]
        with tempfile.TemporaryFile(dir=work) as input, tempfile.TemporaryFile(dir=work) as output, tempfile.TemporaryFile(dir=work) as errors:
            input.write(raw)
            input.seek(0)
            process = subprocess.Popen(command, stdin=input, stdout=output, stderr=errors, env=environment,
                                       close_fds=True, start_new_session=True)
            started = time.monotonic()
            group_stopped = False
            try:
                while process.poll() is None:
                    check()
                    if time.monotonic() - started > timeout:
                        raise TimeoutError('PDF-Verarbeitung hat das Zeitlimit erreicht.')
                    time.sleep(.05)
                # A finished leader does not prove that its process group is gone.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                group_stopped = True
                check()
                output.seek(0)
                encoded = output.read(MAX_JSON + 1)
                if process.returncode or len(encoded) > MAX_JSON:
                    errors.seek(0)
                    detail = errors.read(600).decode('utf-8', errors='replace').strip()
                    raise ValueError(detail or 'PDF-Verarbeitung oder sichere Isolation nicht verfügbar.')
                result = json.loads(encoded)
                if not isinstance(result, dict) or 'path' in result:
                    raise ValueError('Ungültiges PDF-Ergebnis.')
                with copied.open('rb') as unchanged:
                    if hashlib.file_digest(unchanged, 'sha256').hexdigest() != digest.hexdigest():
                        raise ValueError('Die isolierte PDF-Quelle wurde verändert.')
                if action == 'write':
                    with os.fdopen(os.open(work / 'result.pdf', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as pdf:
                        before = os.fstat(pdf.fileno())
                        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_OUTPUT:
                            raise ValueError('PDF-Ergebnis benötigt eine reguläre Datei innerhalb der Größenbegrenzung.')
                        content = pdf.read(MAX_OUTPUT + 1)
                        after = os.fstat(pdf.fileno())
                    if (not content.startswith(b'%PDF-') or len(content) != before.st_size
                            or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                            != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                        raise ValueError('Ungültige oder zu große Ergebnis-PDF.')
                    return dict(pdf=content, report=result, profile=PROFILE)
                return result
            finally:
                if not group_stopped:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                process.wait(timeout=5)
