"""Build-time downloads only. Frozen upstream revisions and verified content."""

import bz2
import hashlib
import http.client
from pathlib import Path
import sys
import time
import urllib.request

# dlib's two files are read by lumen-photo-ai, which pins the same checksums (rust/photo-ai/src/main.rs).
# SigLIP 2 text weights and tokenizer are only used by the build-time prepare command.
MODEL_FILES = {
    "shape_predictor_5_face_landmarks.dat": "c4b1e9804792707d3a405c2c16a80a20269e6675021f64a41d30fffafbc41888",
    "dlib_face_recognition_resnet_model_v1.dat": "55533b28a95800a551ba546ba62fe69625c7e95a7061c338adffead08719da30",
    "siglip2-vision.onnx": "c0573e3f4140c3a7c4e9cc5912bd6b26a033b46a6a8e8af26cbea262b163bcad",
    "text_model.onnx": "baf12d941beabafafb14f7b4adb38dc15be18681b964a84410ec53d9d65e6293",
    "tokenizer.json": "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
}

DLIB = "https://raw.githubusercontent.com/davisking/dlib-models/fd81b6308a6a73d4ce08859eb2f4b628a21e27a2/"
SIGLIP = "https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/resolve/dedd1e35000301332db9d8d769b3c0f9d5af72ad/"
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
    "siglip2-vision.onnx": (SIGLIP + "onnx/vision_model.onnx", 371807752, 371807752),
    "text_model.onnx": (SIGLIP + "onnx/text_model.onnx", 1129469657, 1129469657),
    "tokenizer.json": (SIGLIP + "tokenizer.json", 34363039, 34363039),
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


def fetch(destination, *, prepare=False):
    root = Path(destination)
    root.mkdir(parents=True, exist_ok=True)
    for name, (url, size, unpacked) in SOURCES.items():
        if name in ("text_model.onnx", "tokenizer.json") and not prepare:
            continue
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
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", nargs="?", default="/opt/photo-models")
    parser.add_argument("--prepare", action="store_true", help="also fetch the text model and tokenizer to regenerate prompt vectors")
    args = parser.parse_args()
    fetch(args.destination, prepare=args.prepare)
