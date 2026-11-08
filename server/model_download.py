"""Bounded, hash-verified model download for the isolated media runtimes."""
import hashlib
import os
from pathlib import Path
import tempfile
import time
from urllib.request import urlopen


def download(path, url, expected_size, expected_hash, check, *, staging=None):
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=staging or path.parent)
    try:
        digest = hashlib.sha256()
        size = 0
        started = time.monotonic()
        with os.fdopen(fd, "wb") as destination, urlopen(url, timeout=30) as source:
            while block := source.read(1024 * 1024):
                size += len(block)
                if size > expected_size or time.monotonic() - started > 600:
                    raise ValueError("Model download limit")
                digest.update(block)
                destination.write(block)
            destination.flush()
            os.fsync(destination.fileno())
        if size != expected_size or digest.hexdigest() != expected_hash:
            raise ValueError("Model checksum mismatch")
        check()
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
