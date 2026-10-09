"""Build-time downloads only. Frozen upstream revisions and verified content."""

import bz2
import hashlib
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.photo_models import MODEL_FILES

DLIB = "https://raw.githubusercontent.com/davisking/dlib-models/fd81b6308a6a73d4ce08859eb2f4b628a21e27a2/"
CLIP = "https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K/resolve/1a25a446712ba5ee05982a381eed697ef9b435cf/"
SOURCES = {
    "shape_predictor_5_face_landmarks.dat": (
        DLIB + "shape_predictor_5_face_landmarks.dat.bz2",
        5706710,
        9150489,
    ),
    "dlib_face_recognition_resnet_model_v1.dat": (
        DLIB + "dlib_face_recognition_resnet_model_v1.dat.bz2",
        21428389,
        22466066,
    ),
    "open_clip_model.safetensors": (CLIP + "open_clip_model.safetensors", 605143316, 605143316),
}


def fetch(destination):
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True)
    for name, (url, size, unpacked) in SOURCES.items():
        path = root / name
        if (
            path.exists()
            and path.stat().st_size == unpacked
            and hashlib.file_digest(path.open("rb"), "sha256").hexdigest() == MODEL_FILES[name]
        ):
            continue
        temporary = root / (name + ".download")
        try:
            count = 0
            with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as output:
                while block := response.read(1024 * 1024):
                    count += len(block)
                    if count > size:
                        raise ValueError("Model download exceeds expected size")
                    output.write(block)
            if count != size:
                raise ValueError("Incomplete model download")
            if url.endswith(".bz2"):
                content = bz2.decompress(temporary.read_bytes())
                if len(content) != unpacked:
                    raise ValueError("Invalid model size")
                temporary.write_bytes(content)
            if hashlib.file_digest(temporary.open("rb"), "sha256").hexdigest() != MODEL_FILES[name]:
                raise ValueError("Model checksum mismatch: " + name)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    fetch(sys.argv[1] if len(sys.argv) > 1 else "/opt/photo-models")
