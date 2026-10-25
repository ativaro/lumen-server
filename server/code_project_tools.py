"""Internal, task-bound file handles. Models never select a workroot or an owner."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import stat
import threading
from uuid import uuid4
from fastapi import HTTPException
from . import code_project_storage as snapshots


def directory(path):
    path = Path(path)
    if not path.is_absolute():
        raise HTTPException(503, 'Coding benötigt einen ausdrücklich eingerichteten Dateisystemspeicher.')
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
        return fd
    except OSError:
        os.close(fd)
        raise HTTPException(503, 'Coding-Speicher nicht sicher erreichbar.') from None


def tree(fd):
    files, total, entries = {}, 0, 0

    def walk(parent, prefix=''):
        nonlocal total, entries
        with os.scandir(parent) as rows:
            for row in rows:
                entries += 1
                name = prefix + row.name
                snapshots.path(name)
                if entries > snapshots.MAX_FILES * 17:
                    raise HTTPException(413, 'Zu viele Projektpfade.')
                info = row.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(row.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    try: walk(child, name + '/')
                    finally: os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    if len(files) >= snapshots.MAX_FILES or info.st_size > snapshots.MAX_FILE or total > snapshots.MAX_TOTAL:
                        raise HTTPException(413, 'Projektumfang überschritten.')
                    handle = os.open(row.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                    with os.fdopen(handle, 'rb') as source:
                        opened = os.fstat(source.fileno())
                        if (opened.st_dev, opened.st_ino, opened.st_nlink) != (info.st_dev, info.st_ino, 1):
                            raise HTTPException(409, 'Projektdatei inzwischen verändert.')
                        raw = source.read(snapshots.MAX_FILE + 1)
                    try: files[name] = raw.decode('utf-8')
                    except UnicodeError: raise HTTPException(422, 'Projektdatei ist kein UTF-8-Text.') from None
                else:
                    raise HTTPException(422, 'Links und Spezialdateien sind im Code-Projekt nicht erlaubt.')
    walk(fd)
    snapshots.encode(files)
    return files


class Files:
    """Created by working(), never reconstructed from model arguments."""
    def __init__(self, root, check, readonly=False):
        check()
        self.fd, self.check, self.readonly = os.dup(root) if type(root) is int else directory(root), check, readonly
        self.lock, self.calls = threading.RLock(), 0

    def __enter__(self): return self
    def __exit__(self, *_): os.close(self.fd)

    def _check(self):
        self.check()
        self.calls += 1
        if self.calls > 64:
            raise HTTPException(429, 'Werkzeuglimit dieses Coding-Laufs erreicht.')

    def snapshot(self):
        with self.lock:
            self._check()
            value = tree(self.fd)
            self.check()
            return value

    def read(self, name):
        snapshots.path(name)
        files = self.snapshot()
        if name not in files: raise HTTPException(404, 'Projektdatei nicht gefunden.')
        value = dict(text=files[name], sha256=hashlib.sha256(files[name].encode()).hexdigest())
        self.check()
        return value

    def _parent(self, parts, create=False):
        fd = os.dup(self.fd)
        try:
            for part in parts[:-1]:
                if create:
                    try: os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError: pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd); fd = child
            return fd
        except OSError:
            os.close(fd)
            raise HTTPException(409, 'Projektpfad nicht sicher erreichbar.') from None

    def _edit(self, name, text, expected):
        parts = snapshots.path(name)
        with self.lock:
            self._check()
            if self.readonly: raise HTTPException(403, 'Die Ausgangsfassung ist schreibgeschützt.')
            files = tree(self.fd)
            actual = hashlib.sha256(files[name].encode()).hexdigest() if name in files else None
            if expected != actual or text is None and name not in files:
                raise HTTPException(409, 'Projektdatei inzwischen geändert; bitte neu lesen.')
            if text is None: del files[name]
            else: files[name] = text
            snapshots.encode(files)
            parent = self._parent(parts, create=text is not None)
            temporary = '.lumen-' + uuid4().hex
            try:
                self.check()
                if text is None: os.unlink(parts[-1], dir_fd=parent)
                else:
                    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                    with os.fdopen(fd, 'wb') as destination:
                        destination.write(text.encode()); destination.flush(); os.fsync(destination.fileno())
                    os.replace(temporary, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
                self.check()
            finally:
                try: os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError: pass
                os.close(parent)

    def write(self, name, text, expected_sha256):
        if not isinstance(text, str): raise HTTPException(422, 'Eine Textdatei ist erforderlich.')
        self._edit(name, text, expected_sha256)
    def delete(self, name, expected_sha256): self._edit(name, None, expected_sha256)

    def _seed(self, files):
        snapshots.encode(files)
        for name, text in files.items():
            parts = snapshots.path(name)
            parent = self._parent(parts, create=True)
            try:
                fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                with os.fdopen(fd, 'wb') as output: output.write(text.encode())
            finally: os.close(parent)
        self.check()


def system_devices():
    data = Path(os.getenv('LUMEN_DATA', '.runtime/data')).absolute()
    while not data.exists(): data = data.parent
    return {os.stat('/').st_dev, data.stat().st_dev}


@contextmanager
def workroot():
    from .storage import roots
    selected = os.getenv('LUMEN_CODING_WORK_ROOT', '')
    value = roots().get(selected, {})
    if not selected or value.get('coding') is not True or not value.get('marker') or not value.get('path'):
        raise HTTPException(409, 'Bitte einen eigenen Coding-Dateisystemspeicher freigeben.')
    fd = directory(value['path'])
    try:
        info = os.fstat(fd)
        if info.st_dev in system_devices() or info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise HTTPException(409, 'Coding benötigt eigenen geschützten Speicher außerhalb der Systempartition.')
        marker = os.open('.lumen-storage', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(marker, 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 256 or info.st_uid != os.geteuid() or source.read(257).decode().strip() != value['marker']:
                raise HTTPException(503, 'Coding-Speicherkennung stimmt nicht.')
        space = os.fstatvfs(fd)
        if space.f_bavail * space.f_frsize < 32 * 1024**2:
            raise HTTPException(507, 'Coding-Speicherreserve nicht verfügbar.')
        yield fd
    except (OSError, UnicodeError):
        raise HTTPException(503, 'Coding-Dateisystemspeicher nicht sicher verfügbar.') from None
    finally: os.close(fd)


@contextmanager
def working(task_id, generation, user_id):
    from .db import connection
    from .code_project_runs import guard

    def check():
        with connection(user_id) as db: return guard(db, task_id, generation)

    run = check()
    with workroot() as root:
        try: os.mkdir('coding-work', 0o700, dir_fd=root)
        except FileExistsError: pass
        managed = os.open('coding-work', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        lease = None; name = None
        try:
            info = os.fstat(managed)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_dev != os.fstat(root).st_dev:
                raise HTTPException(503, 'Coding-Arbeitsverzeichnis ist nicht privat.')
            lease = os.open('.slot', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=managed)
            info = os.fstat(lease)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                raise HTTPException(503, 'Coding-Sperre ist ungültig.')
            try: fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: raise HTTPException(503, 'Ein Coding-Arbeitsverzeichnis ist bereits belegt.') from None
            if set(os.listdir(managed)) != {'.slot'}:
                raise HTTPException(503, 'Eine unterbrochene Coding-Arbeitskopie benötigt Prüfung.')
            files = snapshots.load(run['base_snapshot'])
            name = 'run-' + uuid4().hex
            os.mkdir(name, 0o700, dir_fd=managed)
            checkout = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=managed)
            sides = []
            try:
                for side in ('before', 'after'):
                    os.mkdir(side, 0o700, dir_fd=checkout)
                    child = os.open(side, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=checkout)
                    sides.append(child)
                    with Files(child, check) as handle:
                        handle._seed(snapshots.load(run['manual_snapshot']) if side=='after' and run.get('manual_snapshot') else files)
                with Files(sides[0], check, readonly=True) as before, Files(sides[1], check, readonly=run['mode']=='plan') as after:
                    yield before, after, run
            finally:
                for child in sides: os.close(child)
                os.close(checkout)
        finally:
            if name is not None: shutil.rmtree(name, dir_fd=managed)
            if lease is not None: os.close(lease)
            os.close(managed)
