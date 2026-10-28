"""SSH commands share only their assigned private project cache."""

import fcntl
import re
import shutil
import time
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import threading
from code_transfer import MAX_BYTES, snapshot, unpack, parts, receive, delta_manifest


def read(source, size):
    value = bytearray()
    while len(value) < size:
        chunk = source.read(min(65536, size - len(value)))
        if not chunk:
            raise EOFError("SSH transfer interrupted")
        value.extend(chunk)
    return bytes(value)


def frame(kind, value):
    sys.stdout.buffer.write(kind + struct.pack("!I", len(value)) + value)
    sys.stdout.buffer.flush()


@contextmanager
def cache(root, key):
    if not re.fullmatch('[0-9a-f]{64}', key):raise ValueError('Invalid project cache key')
    path=root/('lumen-project-'+key)
    try:
        free=os.statvfs(root)
        if free.f_bavail*free.f_frsize<MAX_BYTES:raise ValueError('Insufficient free space for a new project cache')
        path.mkdir(mode=0o700)
        (path/'.lumen-cache').write_text('lumen-ssh-cache-v1')
    except FileExistsError:
        if path.is_symlink() or not path.is_dir() or path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o077 or (path/'.lumen-cache').is_symlink() or (path/'.lumen-cache').read_text()!='lumen-ssh-cache-v1':raise ValueError('Foreign project cache')
    lock=os.open(path/'.active',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    fcntl.flock(lock,fcntl.LOCK_SH)
    directory=path/'working'
    try:
        directory.mkdir(mode=0o700,exist_ok=True)
        if directory.is_symlink() or directory.stat().st_uid!=os.getuid():raise ValueError('Foreign project directory')
        yield path,directory
    finally:
        os.utime(path,None)
        os.close(lock)
    candidates=sorted(root.glob('lumen-project-*'),key=lambda p:p.lstat().st_mtime)
    for old in candidates:
        if old==path or old.is_symlink() or not old.is_dir() or old.stat().st_mode&0o077:continue
        if len(candidates)<=32 and old.stat().st_mtime>time.time()-7*86400:continue
        marker=old/'.lumen-cache'
        if marker.is_symlink() or not marker.is_file() or marker.read_text()!='lumen-ssh-cache-v1':continue
        descriptor=os.open(old/'.active',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
        try:
            try:fcntl.flock(descriptor,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:continue
            shutil.rmtree(old);candidates.remove(old)
        finally:os.close(descriptor)


@contextmanager
def transfer_lock(path):
    descriptor=os.open(path/'.transfer',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(descriptor,fcntl.LOCK_EX)
        yield
    finally:os.close(descriptor)


def main():
    os.umask(0o077)
    source = sys.stdin.buffer
    size = struct.unpack("!I", read(source, 4))[0]
    if size > 65536:
        raise ValueError("Invalid SSH job header")
    value = json.loads(read(source, size))
    root = Path(value["root"])
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("Build directory unavailable")
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Build directory must belong exclusively to the build account")
    with cache(root,value['cache']) as (cache_path,directory):
        with transfer_lock(cache_path), tempfile.TemporaryFile(dir=root) as archive:
            previous=snapshot(directory,archive,metadata_only=True)
            frame(b'B',json.dumps(previous).encode())
            size=struct.unpack('!I',read(source,4))[0]
            if size>16*1024*1024:raise ValueError('Manifest exceeds transfer budget')
            incoming=json.loads(read(source,size))
            archive_size=struct.unpack('!Q',read(source,8))[0]
            if archive_size>MAX_BYTES+64*1024*1024:raise ValueError('SSH transfer budget exceeded')
            archive.seek(0);archive.truncate()
            remaining=archive_size
            while remaining:
                chunk=read(source,min(65536,remaining));archive.write(chunk);remaining-=len(chunk)
            archive.seek(0)
            with tempfile.TemporaryDirectory(prefix='.lumen-transfer-',dir=root) as changed:
                unpack(archive,changed)
                with open(os.devnull,'wb') as sink:
                    actual=snapshot(changed,sink,metadata_only=True)
                if actual!=delta_manifest(previous,incoming):raise ValueError('Changed input digest mismatch')
                if receive(directory,changed,previous,incoming,'incoming'):raise ValueError('Concurrent project edit during transfer')
        relative = value["directory"]
        if relative:
            parts(relative)
        cwd = (Path(directory) / relative).resolve(strict=True)
        if not cwd.is_relative_to(directory):
            raise ValueError("Foreign command directory")
        env = {key: os.environ[key] for key in ("PATH", "LANG", "HOME", "TMPDIR") if key in os.environ}
        env.update({key: str(port) for key, port in value["ports"].items()})
        process = subprocess.Popen(
            ["/bin/sh", "-c", value["command"]],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        def cancel():
            os.read(0, 1)
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        threading.Thread(target=cancel, daemon=True).start()
        while chunk := process.stdout.read1(65536):
            frame(b"O", chunk)
        code = process.wait()
        with transfer_lock(cache_path), tempfile.TemporaryFile(dir=root) as result:
            manifest = snapshot(directory, result, changed_from=incoming)
            result.seek(0)
            frame(b"M", json.dumps(dict(exit_code=code, manifest=manifest, cache_reused=bool(previous))).encode())
            while chunk := result.read(65536):
                frame(b"A", chunk)
        frame(b"E", b"")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        frame(b"F", b"SSH job or file transfer failed; no unverified result was applied.")
        sys.exit(125)
