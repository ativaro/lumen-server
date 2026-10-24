"""Fresh offline, bounded child. No account, storage or model download access."""

import ctypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import resource
import signal
import sys


def run(directory, models, parent, mime):
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        raise RuntimeError("Parent disappeared")
    # Import libraries before Landlock; decoded pixels and weights are read only after restriction.
    import dlib
    import numpy as np
    import open_clip
    import torch
    from .sandbox import restrict
    from .photo_categories import CATEGORIES, select_categories
    from .photo_models import MODEL_FILES
    from .photo_formats import ALIASES, RAW_MIMES

    # Native codecs must load before restriction, as in photo_decode.run.
    mime = ALIASES.get(mime, mime)
    if mime in RAW_MIMES:
        importlib.import_module('rawpy')

    restrict(
        directory,
        sys.executable,
        0,
        read_only=(models, str(Path(sys.prefix)), str(Path(__file__).parent)),
        network=False,
    )
    resource.setrlimit(resource.RLIMIT_AS, (6 * 1024**3, 6 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (150, 150))
    resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024**2, 512 * 1024**2))
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    for name, expected in MODEL_FILES.items():
        with (Path(models) / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise RuntimeError("Model checksum mismatch")
    from .photo_decode import working_image
    image, _ = working_image(Path(directory) / 'original', mime)
    resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024, 512 * 1024))
    image = image.convert('RGB')
    image.thumbnail((1600, 1600))
    pixels = np.asarray(image)
    detector = dlib.get_frontal_face_detector()
    landmarks = dlib.shape_predictor(str(Path(models) / "shape_predictor_5_face_landmarks.dat"))
    encoder = dlib.face_recognition_model_v1(str(Path(models) / "dlib_face_recognition_resnet_model_v1.dat"))
    faces = []
    for box in detector(pixels, 1)[:100]:
        x, y = max(0, box.left()), max(0, box.top())
        right, bottom = min(image.width, box.right() + 1), min(image.height, box.bottom() + 1)
        if right <= x or bottom <= y:
            continue
        faces.append(
            {
                "box": [
                    x / image.width,
                    y / image.height,
                    (right - x) / image.width,
                    (bottom - y) / image.height,
                ],
                "embedding": list(encoder.compute_face_descriptor(pixels, landmarks(pixels, box))),
            }
        )
    model, _, preprocess = open_clip.create_model_and_transforms(
        "ViT-B-32", pretrained=str(Path(models) / "open_clip_model.safetensors"), device="cpu"
    )
    model.eval()
    tokenizer = open_clip.get_tokenizer("ViT-B-32")
    with torch.inference_mode():
        features = model.encode_image(preprocess(image).unsqueeze(0))
        text = model.encode_text(tokenizer([value[1] for value in CATEGORIES.values()]))
        features = features / features.norm(dim=-1, keepdim=True)
        text = text / text.norm(dim=-1, keepdim=True)
        scores = (features @ text.T)[0].tolist()
    return {"faces": faces, "categories": select_categories(scores)}


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:])), flush=True)
