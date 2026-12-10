"""Build-time only: the two editing networks as ONNX files with the weights of the pinned sources.

usage: convert_photo_edit.py <models>
Reads the three pinned files in <models> (fetch_photo_edit_models.py) and writes next to them
- `birefnet-lite.onnx`: the authors' BiRefNet_lite with the same weights. Their export spells every deformable
  convolution out in about 120 nodes whose intermediate tensors (64 channels x 49 positions at 256 x 256 for the
  largest) take more than 6 GiB; each one becomes the ONNX operator `DeformConv` (opset 19) with the same offsets,
  modulation and weights, which needs about 2 GiB,
- `realesr.onnx`: SRVGGNetCompact holding the parameters of both Real-ESRGAN checkpoints; every convolution
  and PReLU computes `strong` * general-x4v3 + `mild` * general-wdn-x4v3 from two scalar inputs, as the retired
  Python step blended the checkpoints for a strength (input `pixels` 1x3xHxW, output `enlarged` 1x3x4Hx4W),
- `edit.json`: the checksums of the sources and of both exports, and what PyTorch computes with the original
  Real-ESRGAN network for a fixed self-check input.
The exports are not pinned upstream; `lumen-photo-ai` verifies them against `edit.json` and
`lumen-photo-ai check` compares them numerically with the values recorded here and in its source.
"""

import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_photo_edit_models import MODEL_FILES

CUTOUT_SOURCE, CUTOUT = "birefnet-lite-source.onnx", "birefnet-lite.onnx"
STRONG, MILD = "realesr-general-x4v3.pth", "realesr-general-wdn-x4v3.pth"
# The self-check of rust/photo-ai/src/edit.rs uses the same strength and picture size.
STRENGTH, TILE = 0.37, (12, 9)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pattern(width, height):
    """The self-check picture of rust/photo-ai/src/pillow.rs (`pattern`)."""
    import numpy as np

    y, x, channel = np.meshgrid(np.arange(height), np.arange(width), np.arange(3), indexing="ij")
    return ((y * 7 + x * 13 + channel * 31) % 256).astype(np.uint8)


def derive_cutout(root):
    """birefnet-lite.onnx from the authors' file: every `.../atrous_conv` scope (a deformable convolution in 120
    nodes) keeps its offset and modulator convolutions and the bias, and gets one `DeformConv` node in place of the
    rest. The weights and the other nodes stay (the version converter only moves them to opset 19)."""
    import re
    import onnx
    from onnx import helper, numpy_helper, version_converter

    model = version_converter.convert_version(onnx.load(root / CUTOUT_SOURCE), 19)
    graph = model.graph
    scopes = {}
    for node in graph.node:
        if match := re.match(r"(.*/atrous_conv)/", node.name):
            scopes.setdefault(match.group(1), []).append(node)
    if len(scopes) != 20 or {len(nodes) for nodes in scopes.values()} != {120}:
        raise ValueError("BiRefNet_lite is not the pinned export: deformable convolutions " + str(len(scopes)))
    weights = {tensor.name: tensor for tensor in graph.initializer}
    dropped, inserted = set(), {}
    for scope, nodes in scopes.items():
        convolutions = [node for node in nodes if node.op_type == "Conv"]
        by_weight = lambda tail: next(node for node in convolutions if node.input[1].endswith(tail))
        offset, modulator, regular = (by_weight(tail) for tail in ("offset_conv.weight", "modulator_conv.weight", "regular_conv.weight"))
        sigmoid = next(node for node in nodes if node.op_type == "Sigmoid")
        double = next(node for node in nodes if node.op_type == "Mul" and node.input[0] == sigmoid.output[0])
        bias = nodes[-1]
        picture = offset.input[0]
        size = numpy_helper.to_array(weights[regular.input[1]]).shape[2]
        pads = next(attribute for attribute in offset.attribute if attribute.name == "pads").ints
        if bias.op_type != "Add" or bias.input[0] != regular.output[0] or modulator.input[0] != picture:
            raise ValueError("Unexpected deformable convolution: " + scope)
        kept = {node.name for node in (offset, modulator, sigmoid, double, bias)}
        needed = {name for node in (offset, modulator, sigmoid, double, bias) for name in node.input}
        kept |= {node.name for node in nodes if node.op_type == "Constant" and node.output[0] in needed}
        dropped |= {node.name for node in nodes} - kept
        output = scope + "/DeformConv_output_0"
        inserted[bias.name] = helper.make_node(
            "DeformConv", [picture, regular.input[1], offset.output[0], "", double.output[0]], [output],
            name=scope + "/DeformConv", kernel_shape=[size, size], pads=list(pads), strides=[1, 1], dilations=[1, 1],
            group=1, offset_group=1)
        bias.input[0] = output
    ordered = []
    for node in graph.node:
        if node.name not in dropped:
            ordered += [inserted[node.name]] if node.name in inserted else []
            ordered.append(node)
    del graph.node[:]
    graph.node.extend(ordered)
    onnx.checker.check_model(model)
    onnx.save(model, root / CUTOUT)


def convert(models):
    import numpy as np
    import torch
    from torch.nn import functional as F
    from photo_edit_vendor.srvgg_arch import SRVGGNetCompact

    root = Path(models)
    sources = {name: MODEL_FILES[name] for name in (CUTOUT_SOURCE, STRONG, MILD)}
    for name, expected in sources.items():
        if sha256(root / name) != expected:
            raise ValueError("Model checksum mismatch: " + name)
    derive_cutout(root)
    torch.set_num_threads(2)

    strong = torch.load(root / STRONG, map_location="cpu", weights_only=True)["params"]
    mild = torch.load(root / MILD, map_location="cpu", weights_only=True)["params"]
    reference = SRVGGNetCompact(num_conv=32).eval()
    # The original network's values first: the exporter switches a wrapped network's mode back afterwards.
    with torch.inference_mode():
        # The retired step's blend: Python floats times float32 tensors.
        reference.load_state_dict({key: STRENGTH * strong[key] + (1 - STRENGTH) * mild[key] for key in strong})
        tile = torch.from_numpy((pattern(*TILE).astype(np.float32) / 255).transpose(2, 0, 1)).unsqueeze(0)
        enlarged = reference(tile)[0]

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
                "sources": sources,
                "exports": {name: sha256(root / name) for name in (CUTOUT, "realesr.onnx")},
                "strength": STRENGTH,
                # The whole enlarged tile.
                "enlarged": enlarged.flatten().tolist(),
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    convert(*sys.argv[1:])
