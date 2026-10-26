"""Real project trees; all Git processes use the caller's isolated project runner."""
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import shutil
import tarfile
from uuid import uuid4

from fastapi import HTTPException


def relative(value):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise HTTPException(422, 'Bitte einen relativen Projektpfad angeben.')
    parts = PurePosixPath(value).parts
    if value.startswith('/') or '/'.join(parts) != value or any(p in ('.', '..') for p in parts):
        raise HTTPException(422, 'Der Pfad liegt außerhalb des Projekts.')
    return parts


class Repository:
    def __init__(self, root, *, execute, stream, saved_head=None):
        self.root = Path(root)
        self.saved = self.root / 'saved'
        self.working = self.root / 'working'
        self.execute = execute
        self.stream = stream
        self.saved_head = saved_head

    @contextmanager
    def locked(self, *, initializing=False):
        if self.root.is_symlink() or not self.root.is_dir():
            raise HTTPException(409, 'Das Projekt ist noch nicht geöffnet.')
        descriptor = os.open(self.root / '.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            if not initializing and not (self.root / '.ready').is_file():
                raise HTTPException(409, 'Das Projekt wird noch importiert.')
            yield
        finally:
            os.close(descriptor)

    def git(self, folder, *args, index=None):
        return self.execute(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                             '-c', 'user.name=Lumen', '-c', 'user.email=code@lumen.invalid',
                             '--git-dir=' + str(self.saved), '--work-tree=' + str(self.working),
                             *args], folder, **({'env': {'GIT_INDEX_FILE': str(index)}} if index else {}))

    def create(self, remote=None, *, archive=None):
        if remote:
            from urllib.parse import urlsplit
            url = urlsplit(remote)
            if url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment:
                raise HTTPException(422, 'Bitte eine HTTPS-Git-Adresse ohne eingebettete Zugangsdaten angeben.')
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self.locked(initializing=True):
            intent = self.root / '.create.json'
            description = dict(imported=True) if archive is not None else dict(remote=remote)
            if intent.exists() and json.loads(intent.read_text()) != description:
                raise HTTPException(409, 'Dieser Import wurde bereits anders begonnen.')
            ready = self.root / '.ready'
            if ready.is_file():
                return ready.read_text().strip()
            if not intent.exists() and any(p.name != '.lock' for p in self.root.iterdir()):
                raise HTTPException(409, 'Vorhandene Projektdateien ohne Importbeleg werden nicht ersetzt.')
            intent.write_text(json.dumps(description))
            # Only an unfinished, identical import can reach this reset; file writes require .ready.
            for folder in (self.saved, self.working):
                if folder.exists():
                    shutil.rmtree(folder)
                folder.mkdir(mode=0o700)
            if remote:
                self.execute(['git', '-c', 'core.hooksPath=/dev/null', 'clone', '--', remote, str(self.working)],
                             self.root)
            if archive is not None:
                self.unpack(archive)
            self.execute(['git', 'init', '--bare', '--initial-branch=lumen', str(self.saved)], self.root)
            self.git(self.working, 'read-tree', '--empty')
            self.git(self.working, 'add', '--all')
            tree = self.git(self.working, 'write-tree').decode().strip()
            commit = self.git(self.saved, 'commit-tree', tree, '-m', 'Projekt erstellt').decode().strip()
            self.git(self.saved, 'update-ref', 'refs/heads/lumen', commit)
            ready.write_text(commit)
            return commit

    def unpack(self, chunks):
        class Input(io.RawIOBase):
            def __init__(self):
                self.chunks, self.pending = iter(chunks), b''

            def readable(self):
                return True

            def readinto(self, target):
                while not self.pending:
                    self.pending = next(self.chunks, b'')
                    if not self.pending:
                        return 0
                size = min(len(target), len(self.pending))
                target[:size], self.pending = self.pending[:size], self.pending[size:]
                return size

        stream = Input()
        # The import has no engine yet. Every parent is still opened without following links.
        with tarfile.open(fileobj=stream, mode='r|') as archive:
            directories = []
            for member in archive:
                name = member.name.rstrip('/')
                if name in ('', '.'):
                    continue
                if name.startswith('./'):
                    name = name[2:]
                with self.parent(name, create=True) as (parent, leaf):
                    if member.isdir():
                        try:
                            os.mkdir(leaf, 0o700, dir_fd=parent)
                        except FileExistsError:
                            descriptor = os.open(leaf, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                            os.close(descriptor)
                        directories.append((name, member.mode & 0o777))
                    elif member.isreg():
                        descriptor = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                        with os.fdopen(descriptor, 'wb') as output, archive.extractfile(member) as source:
                            shutil.copyfileobj(source, output, 65536)
                            os.fchmod(output.fileno(), member.mode & 0o777)
                    elif member.issym():
                        os.symlink(member.linkname, leaf, dir_fd=parent)
                    else:
                        raise HTTPException(422, 'Der Ordner enthält einen nicht unterstützten Dateityp.')
            for name, mode in reversed(directories):
                with self.parent(name) as (parent, leaf):
                    descriptor = os.open(leaf, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                    try:
                        os.fchmod(descriptor, mode)
                    finally:
                        os.close(descriptor)
        # Consume the HTTP terminator before publishing the imported tree.
        while stream.readinto(bytearray(65536)):
            pass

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

    @contextmanager
    def source(self, name):
        with self.parent(name) as (parent, leaf):
            descriptor = self.open_file(parent, leaf)
            with os.fdopen(descriptor, 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise HTTPException(422, 'Dieser Projektpfad ist keine reguläre Datei.')
                yield source

    def read(self, name):
        with self.source(name) as source:
            return source.read()

    def write(self, name, chunks, *, expected, executable=None):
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
                    try:
                        mode = os.stat(leaf, dir_fd=parent, follow_symlinks=False).st_mode
                    except FileNotFoundError:
                        mode = 0o600
                    os.fchmod(output.fileno(), 0o700 if executable else 0o600 if executable is False else stat.S_IMODE(mode))
                    digest = hashlib.sha256()
                    for chunk in chunks:
                        output.write(chunk)
                        digest.update(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if current() != expected:
                    raise HTTPException(409, 'Die Datei wurde während des Speicherns geändert.')
                os.replace(temporary, leaf, src_dir_fd=parent, dst_dir_fd=parent)
                os.fsync(parent)
                return digest.hexdigest()
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent)
                except FileNotFoundError:
                    pass

    def list(self, name=''):
        with self.parent((name + '/' if name else '') + '.lumen-directory') as (folder, _), os.scandir(folder) as entries:
            return sorted((dict(name=e.name, directory=e.is_dir(follow_symlinks=False),
                                symlink=e.is_symlink(), size=e.stat(follow_symlinks=False).st_size)
                           for e in entries if e.name != '.git'), key=lambda e: (not e['directory'], e['name']))

    def head(self):
        if self.saved_head is not None:
            return self.saved_head
        return self.git(self.saved, 'rev-parse', 'HEAD').decode().strip()

    def tree(self):
        temporary = self.root / 'tmp' / ('review-index-' + uuid4().hex)
        temporary.parent.mkdir(exist_ok=True, mode=0o700)
        try:
            self.git(self.working, 'read-tree', self.head(), index=temporary)
            self.git(self.working, 'add', '--all', index=temporary)
            return self.git(self.working, 'write-tree', index=temporary).decode().strip()
        finally:
            temporary.unlink(missing_ok=True)

    def changes(self):
        saved_tree=self.git(self.saved,'rev-parse',self.head()+'^{tree}').decode().strip()
        return saved_tree!=self.tree()

    def diff_stream(self,tree):
        if not isinstance(tree,str) or not __import__('re').fullmatch('[0-9a-f]{40,64}',tree):
            raise HTTPException(422,'Ungültige Prüffassung.')
        return self.stream(['git','--git-dir='+str(self.saved),'--work-tree='+str(self.working),
            'diff','--no-ext-diff','--no-textconv',self.head(),tree,'--'],self.working)

    def diff(self,tree,*,offset=0):
        if offset<0:raise HTTPException(422,'Ungültige Diff-Position.')
        stream=self.diff_stream(tree);position=0;output=bytearray();limit=65536
        try:
            for chunk in stream:
                following=position+len(chunk)
                if following>offset:output.extend(chunk[max(0,offset-position):])
                position=following
                if len(output)>limit:break
            more=len(output)>limit
            return dict(output=bytes(output[:limit]).decode(errors='replace'),offset=offset,
                next=offset+limit if more else None)
        finally:stream.close()

    def apply(self, expected_head, expected_tree=None):
        with self.locked():
            if self.head() != expected_head:
                raise HTTPException(409, 'Die gespeicherte Fassung wurde inzwischen geändert.')
            tree = self.tree()
            if expected_tree is not None and tree != expected_tree:
                raise HTTPException(409, 'Die Prüffassung wurde inzwischen geändert. Bitte erneut prüfen.')
            following = self.git(self.working, 'commit-tree', tree, '-p', expected_head,
                                 '-m', 'Geprüfte Änderungen').decode().strip()
            self.git(self.saved, 'update-ref', 'refs/lumen-history/' + following, following)
            if self.saved_head is None:
                self.git(self.saved, 'update-ref', 'refs/heads/lumen', following, expected_head)
            return following
