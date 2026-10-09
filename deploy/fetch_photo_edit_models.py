"""Build-time acquisition of exact official image-edit weights, never at request time."""

import hashlib
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.photo_edit_models import MODEL_FILES

SOURCES = {
    "u2net.pth": (
        "https://drive.usercontent.google.com/download?id=1ao1ovG1Qtx4b7EoskHXmi2E9rp5CHLcZ&export=download&confirm=t",
        176290937,
    ),
    "realesr-general-x4v3.pth": (
        "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth",
        4885111,
    ),
    "realesr-general-wdn-x4v3.pth": (
        "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-wdn-x4v3.pth",
        4885111,
    ),
}


def fetch(destination):
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True)
    for name, (url, size) in SOURCES.items():
        path = root / name
        if path.is_file() and path.stat().st_size == size:
            with path.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() == MODEL_FILES[name]:
                    continue
        temporary = root / (name + ".download")
        try:
            count = 0
            with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
                while block := response.read(1024 * 1024):
                    count += len(block)
                    if count > size:
                        raise ValueError("Unexpected model size")
                    output.write(block)
            if count != size:
                raise ValueError("Incomplete model download")
            with temporary.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != MODEL_FILES[name]:
                    raise ValueError("Model checksum mismatch")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    fetch(sys.argv[1])
