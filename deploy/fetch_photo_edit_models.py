"""Build-time acquisition of exact official image-edit weights, never at request time."""

import hashlib
from pathlib import Path
import sys
import urllib.request

# Only the inputs of convert_photo_edit.py; lumen-photo-ai names the same checksums as the identity of its
# exports (rust/photo-ai/src/edit.rs).
MODEL_FILES = {
    "u2net.pth": "10025a17f49cd3208afc342b589890e402ee63123d6f2d289a4a0903695cce58",
    "realesr-general-x4v3.pth": "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
    "realesr-general-wdn-x4v3.pth": "1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca",
}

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
