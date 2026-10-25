"""Real project trees; all Git processes use the caller's isolated project runner."""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
from uuid import uuid4

from fastapi import HTTPException


def relative(value):
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        raise HTTPException(422, 'Bitte einen relativen Projektpfad angeben.')
    parts = PurePosixPath(value).parts
    if value.startswith('/') or '/'.join(parts) != value or any(p in ('.', '..') for p in parts):
        raise HTTPException(422, 'Der Pfad liegt außerhalb des Projekts.')
    return parts


class Repository:
    def __init__(self, root, *, execute):
        self.root = Path(root)
        self.saved = self.root / 'saved'
        self.working = self.root / 'working'
        self.execute = execute

    @contextmanager
    def locked(self):
        if self.root.is_symlink() or not self.root.is_dir():
            raise HTTPException(409, 'Das Projekt ist noch nicht geöffnet.')
        descriptor = os.open(self.root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def git(self, folder, *args, adopt=False):
        return self.execute(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                             '-c', 'user.name=Lumen', '-c', 'user.email=code@lumen.invalid',
                             *args], folder, adopt=adopt)

    def create(self):
        try:
            self.root.mkdir(parents=True, mode=0o700)
        except FileExistsError:
            raise HTTPException(409, 'Das Projektverzeichnis existiert bereits.') from None
        self.saved.mkdir(mode=0o700)
        self.git(self.saved, 'init', '--initial-branch=lumen', adopt=True)
        self.git(self.saved, 'commit', '--allow-empty', '-m', 'Projekt erstellt', adopt=True)
        self.git(self.root, 'clone', '--no-hardlinks', '--', str(self.saved), str(self.working), adopt=True)

    @contextmanager
    def parent(self, value, *, create=False):
        parts = relative(value)
        descriptor = os.open(self.working, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for component in parts[:-1]:
                if create:
                    try:
                        os.mkdir(component, 0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = following
        except OSError as error:
            os.close(descriptor)
            raise HTTPException(409, 'Der Projektpfad ist nicht mehr sicher erreichbar.') from error
        try:
            yield descriptor, parts[-1]
        finally:
            os.close(descriptor)

    def open_file(self, parent, leaf):
        try:
            return os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            raise
        except OSError as error:
            raise HTTPException(409, 'Die Projektdatei wurde inzwischen ersetzt.') from error

    def read(self, name):
        with self.parent(name) as (parent, leaf):
            descriptor = self.open_file(parent, leaf)
            with os.fdopen(descriptor, 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise HTTPException(422, 'Dieser Projektpfad ist keine reguläre Datei.')
                return source.read()

    def write(self, name, chunks, *, expected):
        with self.locked(), self.parent(name, create=True) as (parent, leaf):
            def current():
                try:
                    descriptor = self.open_file(parent, leaf)
                except FileNotFoundError:
                    return None
                with os.fdopen(descriptor, 'rb') as source:
                    info = os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise HTTPException(409, 'Die Projektdatei wurde inzwischen ersetzt.')
                    return hashlib.file_digest(source, 'sha256').hexdigest()
            if current() != expected:
                raise HTTPException(409, 'Die Datei wurde inzwischen geändert. Bitte neu laden.')
            temporary = '.lumen-write-' + uuid4().hex
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            try:
                with os.fdopen(descriptor, 'wb') as output:
                    for chunk in chunks:
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if current() != expected:
                    raise HTTPException(409, 'Die Datei wurde während des Speicherns geändert.')
                os.replace(temporary, leaf, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass

    def list(self, name=''):
        folder = self.working if not name else self.working.joinpath(*relative(name))
        if folder.is_symlink() or not folder.resolve().is_relative_to(self.working.resolve()):
            raise HTTPException(422, 'Der Ordner liegt außerhalb des Projekts.')
        with os.scandir(folder) as entries:
            return sorted((dict(name=e.name, directory=e.is_dir(follow_symlinks=False),
                                size=e.stat(follow_symlinks=False).st_size)
                           for e in entries if e.name != '.git'), key=lambda e: (not e['directory'], e['name']))

    def head(self):
        return self.git(self.saved, 'rev-parse', 'HEAD').decode().strip()

    def changes(self):
        tracked = self.git(self.working, 'diff', '--name-status', self.head(), '--').decode()
        untracked = self.git(self.working, 'ls-files', '--others', '--exclude-standard').decode()
        return dict(tracked=tracked, untracked=untracked) if tracked or untracked else None

    def apply(self, expected_head):
        with self.locked():
            if self.head() != expected_head:
                raise HTTPException(409, 'Die gespeicherte Fassung wurde inzwischen geändert.')
            self.git(self.working, 'add', '--all')
            if self.git(self.working, 'status', '--porcelain'):
                self.git(self.working, 'commit', '-m', 'Geprüfte Änderungen')
            following = self.git(self.working, 'rev-parse', 'HEAD').decode().strip()
            self.git(self.saved, 'fetch', '--no-tags', str(self.working), following, adopt=True)
            self.git(self.saved, 'reset', '--hard', following, adopt=True)
            return following
