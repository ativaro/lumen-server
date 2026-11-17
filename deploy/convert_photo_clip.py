"""Build-time only: the CLIP image encoder as ONNX and the text features of the fixed prompts.

usage: convert_photo_clip.py <models> <categories.json>
Reads the pinned `open_clip_model.safetensors` in <models> and writes next to it
- `clip-image.onnx`: the image encoder (input `pixels` 1x3x224x224, output `features` 1x512),
- `clip.json`: the checksum of that export and of the weights, the prompts, their normalised text
  features and the image features PyTorch computes for the fixed self-check picture.
The export is not pinned upstream; `lumen-photo-ai` verifies it against `clip.json` and
`lumen-photo-ai check` compares it numerically with the PyTorch features recorded here.
"""

import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_photo_models import MODEL_FILES


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def convert(models, categories):
    import numpy as np
    import open_clip
    from PIL import Image
    import torch

    root = Path(models)
    source = root / "open_clip_model.safetensors"
    if sha256(source) != MODEL_FILES[source.name]:
        raise ValueError("Model checksum mismatch: " + source.name)
    prompts = [prompt for _, prompt in json.loads(Path(categories).read_text())]
    torch.set_num_threads(2)
    model, _, preprocess = open_clip.create_model_and_transforms("ViT-B-32", pretrained=str(source), device="cpu")
    model.eval()
    # The exporter has no symbol for the attention fast path; the plain path computes the same.
    torch.backends.mha.set_fastpath_enabled(False)

    torch.onnx.export(
        model.visual,  # encode_image without normalisation
        torch.zeros(1, 3, 224, 224),
        str(root / "clip-image.onnx"),
        input_names=["pixels"],
        output_names=["features"],
        opset_version=17,
        dynamo=False,
    )
    # The self-check picture of rust/photo-ai/src/clip.rs (`probe`).
    index = np.arange(224 * 224 * 3)
    pixel, channel = index // 3, index % 3
    probe = ((pixel // 224 * 7 + pixel % 224 * 13 + channel * 31) % 256).astype(np.uint8).reshape(224, 224, 3)
    with torch.inference_mode():
        text = model.encode_text(open_clip.get_tokenizer("ViT-B-32")(prompts))
        text = text / text.norm(dim=-1, keepdim=True)
        features = model.encode_image(preprocess(Image.fromarray(probe)).unsqueeze(0))
        features = features / features.norm(dim=-1, keepdim=True)
    (root / "clip.json").write_text(
        json.dumps(
            {
                "source_sha256": MODEL_FILES[source.name],
                "model_sha256": sha256(root / "clip-image.onnx"),
                "prompts": prompts,
                "text": text.tolist(),
                "probe": features[0].tolist(),
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    convert(*sys.argv[1:])
