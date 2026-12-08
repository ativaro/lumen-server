"""Build-time downloads only. Frozen upstream revisions and verified content."""

import bz2
import hashlib
import http.client
from pathlib import Path
import sys
import time
import urllib.request

# dlib's two files are read by lumen-photo-ai, which pins the same checksums (rust/photo-ai/src/main.rs).
# The CLIP weights are only the input of convert_photo_clip.py and do not ship.
MODEL_FILES = {
    "shape_predictor_5_face_landmarks.dat": "c4b1e9804792707d3a405c2c16a80a20269e6675021f64a41d30fffafbc41888",
    "dlib_face_recognition_resnet_model_v1.dat": "55533b28a95800a551ba546ba62fe69625c7e95a7061c338adffead08719da30",
    "open_clip_model.safetensors": "ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6",
}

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


def download(url, target, size, attempts=5, pause=time.sleep):
    """Write exactly `size` bytes of `url` to `target`; a broken transfer continues where it stopped."""
    target.unlink(missing_ok=True)
    reason = ""
    for attempt in range(attempts):
        pause(5 * attempt)
        have = target.stat().st_size if target.exists() else 0
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                if response.headers.get_content_type() == "text/html":
                    reason = "the server sent a web page instead of the file (quota or block)"
                else:
                    reason = "the transfer ended early"
                    with target.open("ab" if response.status == 206 else "wb") as output:
                        while block := response.read(1024 * 1024):
                            output.write(block)
                            if output.tell() > size:
                                raise ValueError(f"Model download exceeds expected size: {url}")
        except (OSError, http.client.HTTPException) as error:
            reason = str(error)
        got = target.stat().st_size if target.exists() else 0
        if got == size:
            return
        message = f"Incomplete model download: {got} of {size} bytes from {url} ({reason})"
        print(f"Attempt {attempt + 1} of {attempts}: {message}", file=sys.stderr, flush=True)
    raise ValueError(message)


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
            download(url, temporary, size)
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
