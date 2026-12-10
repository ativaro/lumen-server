"""Build-time acquisition of exact official image-edit models, never at request time."""

import hashlib
from pathlib import Path
import sys

from fetch_photo_models import download

# BiRefNet_lite (MIT) is the authors' ONNX file and, like the Real-ESRGAN checkpoints, only the input of
# convert_photo_edit.py. lumen-photo-ai names the same checksums as the identity of the models
# (rust/photo-ai/src/edit.rs).
MODEL_FILES = {
    "birefnet-lite-source.onnx": "5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333",
    "realesr-general-x4v3.pth": "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
    "realesr-general-wdn-x4v3.pth": "1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca",
}

SOURCES = {
    "birefnet-lite-source.onnx": (
        "https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/de15b22ba131738a16dff04aab8bdf8dc32e3ac1/onnx/model.onnx",
        224005088,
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
            download(url, temporary, size)
            with temporary.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != MODEL_FILES[name]:
                    raise ValueError("Model checksum mismatch: " + name)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    fetch(sys.argv[1])
