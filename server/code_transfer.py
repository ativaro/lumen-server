"""Bounded project snapshots. Never follow links while crossing a machine boundary."""

from contextlib import contextmanager
import hashlib
import errno
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import stat
import tarfile

MAX_BYTES = 512 * 1024 * 1024
MAX_FILES = 100000


def parts(name):
    value = PurePosixPath(name)
    if (
        not name
        or name == "."
        or value.is_absolute()
        or str(value) != name
        or ".." in value.parts
        or "\x00" in name
    ):
        raise ValueError("Invalid project path")
    return value.parts


@contextmanager
def parent(root, name, create=False):
    components = parts(name)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in components[:-1]:
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            following = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = following
        yield fd, components[-1]
    finally:
        os.close(fd)


def link(name, target):
    if not target or target.startswith("/") or "\x00" in target:
        raise ValueError("External project symlink")
    resolved = os.path.normpath(str(PurePosixPath(name).parent / target))
    parts(resolved)


def snapshot(root, output, *, include_git=True):
    manifest, size, count = {}, 0, 0
    with tarfile.open(fileobj=output, mode="w") as archive:
        for folder, directories, files, fd in os.fwalk(root, follow_symlinks=False):
            directories.sort()
            for leaf in sorted(directories + files):
                name = (Path(folder) / leaf).relative_to(root).as_posix()
                if (
                    name == ".lumen-results"
                    or name.startswith(".lumen-results/")
                    or not include_git
                    and (name == ".git" or name.startswith(".git/"))
                ):
                    if leaf in directories:
                        directories.remove(leaf)
                    continue
                info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
                count += 1
                if count > MAX_FILES:
                    raise ValueError("Project exceeds file transfer budget")
                item = tarfile.TarInfo(name)
                item.mode = info.st_mode & 0o777
                if stat.S_ISDIR(info.st_mode):
                    item.type = tarfile.DIRTYPE
                    archive.addfile(item)
                elif stat.S_ISLNK(info.st_mode):
                    target = os.readlink(leaf, dir_fd=fd)
                    link(name, target)
                    item.type = tarfile.SYMTYPE
                    item.linkname = target
                    manifest[name] = dict(link=target)
                    archive.addfile(item)
                elif stat.S_ISREG(info.st_mode):
                    descriptor = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                    with os.fdopen(descriptor, "rb") as source:
                        current = os.fstat(source.fileno())
                        if not stat.S_ISREG(current.st_mode):
                            raise ValueError("Project entry changed")
                        size += current.st_size
                        if size > MAX_BYTES:
                            raise ValueError("Project exceeds file transfer budget")
                        digest = hashlib.file_digest(source, "sha256").hexdigest()
                        source.seek(0)
                        item.size = current.st_size
                        item.mode = current.st_mode & 0o777
                        archive.addfile(item, source)
                        if os.fstat(source.fileno()).st_mtime_ns != current.st_mtime_ns:
                            raise ValueError("Project changed during transfer")
                        manifest[name] = dict(sha256=digest, mode=item.mode)
                else:
                    raise ValueError("Unsupported project entry")
    return manifest


def unpack(source, root):
    size, count, seen = 0, 0, set()
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for item in archive:
            parts(item.name)
            if item.name in seen:
                raise ValueError("Duplicate project path")
            seen.add(item.name)
            count += 1
            size += item.size
            if count > MAX_FILES or size > MAX_BYTES:
                raise ValueError("Project exceeds file transfer budget")
            with parent(root, item.name, create=True) as (fd, leaf):
                if item.isdir():
                    try:
                        os.mkdir(leaf, 0o700, dir_fd=fd)
                    except FileExistsError:
                        descriptor = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        os.close(descriptor)
                elif item.issym():
                    link(item.name, item.linkname)
                    os.symlink(item.linkname, leaf, dir_fd=fd)
                elif item.isreg():
                    descriptor = os.open(
                        leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
                    )
                    with os.fdopen(descriptor, "wb") as target, archive.extractfile(item) as data:
                        while chunk := data.read(65536):
                            target.write(chunk)
                        os.fchmod(target.fileno(), item.mode & 0o777)
                else:
                    raise ValueError("Unsupported project archive entry")


def stamp(root, name):
    try:
        with parent(root, name) as (fd, leaf):
            info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                return dict(directory=True)
            if stat.S_ISLNK(info.st_mode):
                return dict(link=os.readlink(leaf, dir_fd=fd))
            descriptor = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(descriptor, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError("Not a project file")
                return dict(
                    sha256=hashlib.file_digest(source, "sha256").hexdigest(), mode=info.st_mode & 0o777
                )
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return dict(unavailable=True)
        raise


def receive(root, result, before, after, identity):
    """Return only changed files; preserve local edits and both sides of a conflict."""
    conflicts = []
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    for name in changed:
        current = stamp(root, name)
        if current == after.get(name):
            continue
        destination = name
        if current != before.get(name):
            conflicts.append(name)
            if name not in after:
                continue
            destination = ".lumen-results/" + identity + "/" + name
        with parent(root, destination, create=True) as (fd, leaf):
            value = after.get(name)
            if value is None:
                os.unlink(leaf, dir_fd=fd)
                continue
            temporary = ".lumen-transfer-" + secrets.token_hex(16)
            try:
                if "link" in value:
                    link(destination, value["link"])
                    os.symlink(value["link"], temporary, dir_fd=fd)
                else:
                    descriptor = os.open(
                        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
                    )
                    with (
                        os.fdopen(descriptor, "wb") as target,
                        parent(result, name) as (source_fd, source_leaf),
                    ):
                        descriptor = os.open(source_leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=source_fd)
                        with os.fdopen(descriptor, "rb") as source:
                            while chunk := source.read(65536):
                                target.write(chunk)
                        os.fchmod(target.fileno(), value["mode"])
                os.replace(temporary, leaf, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
    deleted = [name for name in conflicts if name not in after]
    if deleted:
        with parent(root, ".lumen-results/" + identity + "/deleted.json", create=True) as (fd, leaf):
            descriptor = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(descriptor, "w") as output:
                json.dump(deleted, output)
    return conflicts
