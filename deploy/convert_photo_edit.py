"""Build-time only: the photo editing networks as ONNX with the weights of the pinned checkpoints.

usage: convert_photo_edit.py <models>
Reads the three pinned checkpoints in <models> (fetch_photo_edit_models.py) and writes next to them
- `u2net.onnx`: U²-Net's first output (input `pixels` 1x3x320x320, output `mask` 1x1x320x320),
- `realesr.onnx`: SRVGGNetCompact holding the parameters of both Real-ESRGAN checkpoints; every convolution
  and PReLU computes `strong` * general-x4v3 + `mild` * general-wdn-x4v3 from two scalar inputs, as the retired
  Python step blended the checkpoints for a strength (input `pixels` 1x3xHxW, output `enlarged` 1x3x4Hx4W),
- `edit.json`: the checksums of the checkpoints and of both exports, and what PyTorch computes with the
  original networks for fixed self-check inputs.
The exports are not pinned upstream; `lumen-photo-ai` verifies them against `edit.json` and
`lumen-photo-ai check` compares them numerically with the PyTorch values recorded here.
"""

import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_photo_edit_models import MODEL_FILES

STRONG, MILD = "realesr-general-x4v3.pth", "realesr-general-wdn-x4v3.pth"
# The self-check of rust/photo-ai/src/edit.rs uses the same strength and picture sizes.
STRENGTH, CUTOUT, TILE = 0.37, (320, 320), (12, 9)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pattern(width, height):
    """The self-check picture of rust/photo-ai/src/pillow.rs (`pattern`)."""
    import numpy as np

    y, x, channel = np.meshgrid(np.arange(height), np.arange(width), np.arange(3), indexing="ij")
    return ((y * 7 + x * 13 + channel * 31) % 256).astype(np.uint8)


def convert(models):
    import numpy as np
    import torch
    from torch.nn import functional as F
    from photo_edit_vendor.srvgg_arch import SRVGGNetCompact
    from photo_edit_vendor.u2net import U2NET

    root = Path(models)
    for name, expected in MODEL_FILES.items():
        if sha256(root / name) != expected:
            raise ValueError("Model checksum mismatch: " + name)
    torch.set_num_threads(2)

    cutout = U2NET(3, 1).eval()
    cutout.load_state_dict(torch.load(root / "u2net.pth", map_location="cpu", weights_only=True))
    strong = torch.load(root / STRONG, map_location="cpu", weights_only=True)["params"]
    mild = torch.load(root / MILD, map_location="cpu", weights_only=True)["params"]
    reference = SRVGGNetCompact(num_conv=32).eval()
    # The original networks' values first: the exporter switches a wrapped network's mode back afterwards.
    with torch.inference_mode():
        pixels = pattern(*CUTOUT).astype(np.float32)
        pixels /= max(1, float(pixels.max()))
        pixels = (pixels - np.array([0.485, 0.456, 0.406], dtype=np.float32)) / np.array(
            [0.229, 0.224, 0.225], dtype=np.float32
        )
        mask = cutout(torch.from_numpy(pixels.transpose(2, 0, 1)).unsqueeze(0))[0][0, 0]
        # The retired step's blend: Python floats times float32 tensors.
        reference.load_state_dict({key: STRENGTH * strong[key] + (1 - STRENGTH) * mild[key] for key in strong})
        tile = torch.from_numpy((pattern(*TILE).astype(np.float32) / 255).transpose(2, 0, 1)).unsqueeze(0)
        enlarged = reference(tile)[0]

    class First(torch.nn.Module):
        def __init__(self, network):
            super().__init__()
            self.network = network

        def forward(self, pixels):
            return self.network(pixels)[0]

    torch.onnx.export(
        First(cutout).eval(),
        torch.zeros(1, 3, CUTOUT[1], CUTOUT[0]),
        str(root / "u2net.onnx"),
        input_names=["pixels"],
        output_names=["mask"],
        opset_version=17,
        dynamo=False,
    )

    class Blend(torch.nn.Module):
        def __init__(self):
            super().__init__()
            for index, key in enumerate(strong):
                self.register_buffer(f"strong_{index}", strong[key])
                self.register_buffer(f"mild_{index}", mild[key])

        def forward(self, pixels, strong_weight, mild_weight):
            names = {key: index for index, key in enumerate(strong)}

            def mixed(key):
                index = names[key]
                return strong_weight * getattr(self, f"strong_{index}") + mild_weight * getattr(self, f"mild_{index}")

            out = pixels
            for index, layer in enumerate(reference.body):
                if isinstance(layer, torch.nn.Conv2d):
                    out = F.conv2d(out, mixed(f"body.{index}.weight"), mixed(f"body.{index}.bias"), padding=1)
                else:
                    out = F.prelu(out, mixed(f"body.{index}.weight"))
            return F.pixel_shuffle(out, 4) + F.interpolate(pixels, scale_factor=4, mode="nearest")

    scalar = torch.tensor(0.5)
    torch.onnx.export(
        Blend().eval(),
        (torch.zeros(1, 3, 64, 64), scalar, scalar),
        str(root / "realesr.onnx"),
        input_names=["pixels", "strong", "mild"],
        output_names=["enlarged"],
        dynamic_axes={"pixels": {2: "height", 3: "width"}, "enlarged": {2: "height4", 3: "width4"}},
        opset_version=17,
        dynamo=False,
    )

    (root / "edit.json").write_text(
        json.dumps(
            {
                "sources": MODEL_FILES,
                "exports": {name: sha256(root / name) for name in ("u2net.onnx", "realesr.onnx")},
                "strength": STRENGTH,
                # Every eighth row and column of the mask; the whole enlarged tile.
                "mask": mask[::8, ::8].flatten().tolist(),
                "enlarged": enlarged.flatten().tolist(),
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    convert(*sys.argv[1:])
