"""One SSH job, in a fresh private directory belonging to the build account."""

import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import threading
from code_transfer import MAX_BYTES, snapshot, unpack, parts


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
    archive_size = struct.unpack("!Q", read(source, 8))[0]
    if archive_size > MAX_BYTES + 64 * 1024 * 1024:
        raise ValueError("SSH transfer budget exceeded")
    with (
        tempfile.TemporaryDirectory(prefix="lumen-job-", dir=root) as directory,
        tempfile.TemporaryFile(dir=root) as archive,
    ):
        remaining = archive_size
        while remaining:
            chunk = read(source, min(65536, remaining))
            archive.write(chunk)
            remaining -= len(chunk)
        archive.seek(0)
        unpack(archive, directory)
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
        with tempfile.TemporaryFile(dir=root) as result:
            manifest = snapshot(directory, result)
            result.seek(0)
            frame(b"M", json.dumps(dict(exit_code=code, manifest=manifest)).encode())
            while chunk := result.read(65536):
                frame(b"A", chunk)
        frame(b"E", b"")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        frame(b"F", b"SSH job or file transfer failed; no unverified result was applied.")
        sys.exit(125)
