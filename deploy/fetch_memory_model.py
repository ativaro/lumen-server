"""Bundle the existing pinned search runtime and model at image build time."""

import hashlib
from pathlib import Path
import subprocess
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.memory_install import install, supported


def download(url, path, digest, size):
    temporary = path.with_name(path.name + ".download")
    try:
        count = 0
        with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
            while block := response.read(1024 * 1024):
                count += len(block)
                if count > size:
                    raise ValueError("Search model download exceeds expected size")
                output.write(block)
        if count != size:
            raise ValueError("Incomplete search model download")
        with temporary.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("Search model checksum mismatch")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def bundle(destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    if not supported():
        print("Search runtime unsupported on this platform; text search remains available.")
        return
    install(
        destination, run=lambda command: subprocess.run(command, check=True), download=download, report=print
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: fetch_memory_model.py BUNDLE_DIRECTORY")
    bundle(sys.argv[1])
