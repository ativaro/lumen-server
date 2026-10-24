"""Local, offline image-model qualification; immutable input and separate PNG result."""

import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import resource
import signal
import sys


def run(directory, models, parent):
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        raise RuntimeError("Parent disappeared")
    import numpy as np
    import torch
    import torch.utils.serialization.config  # Preload lazy code before filesystem restriction.
    from PIL import Image, ImageCms, ImageOps
    from .sandbox import restrict
    from .photo_edit_models import MODEL_FILES
    from .photo_edit_vendor.u2net import U2NET
    from .photo_edit_vendor.srvgg_arch import SRVGGNetCompact

    restrict(
        directory,
        sys.executable,
        0,
        read_only=(models, str(Path(sys.prefix)), str(Path(__file__).parent)),
        network=False,
    )
    resource.setrlimit(resource.RLIMIT_AS, (6 * 1024**3, 6 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 900))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024**2, 64 * 1024**2))
    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    root = Path(directory)
    recipe = json.loads((root / "recipe.json").read_text())
    operation = recipe["operation"]
    if operation not in ("cutout", "upscale", "restore"):
        raise ValueError("Unknown operation")
    selected = (
        ["u2net.pth"]
        if operation == "cutout"
        else ["realesr-general-x4v3.pth", "realesr-general-wdn-x4v3.pth"]
    )
    for name in selected:
        with (Path(models) / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != MODEL_FILES[name]:
                raise RuntimeError("Model checksum mismatch")
    Image.MAX_IMAGE_PIXELS = 40000000
    source_path = root / "edit-source.png"
    if not source_path.is_file():
        source_path = root / "original"
    with source_path.open("rb") as stream:
        header = stream.read(26)
    if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) > 24 and header[24] > 8:
        raise ValueError("Unqualified 16-bit model input")
    with Image.open(source_path) as source:
        if source.format not in ("JPEG", "PNG") or source.width * source.height > 8000000:
            raise ValueError("Model input exceeds 8 MP or has an unsupported format")
        image = ImageOps.exif_transpose(source)
        alpha = (
            image.convert("RGBA").getchannel("A")
            if "A" in image.getbands() or "transparency" in image.info
            else None
        )
        profile = image.info.get("icc_profile")
        if profile:
            image = ImageCms.profileToProfile(
                image,
                ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"),
                outputMode="RGB",
            )
        else:
            if image.mode in ("I", "I;16", "F") or image.info.get("gamma", 0.45455) not in (0.45455, 0.4545):
                raise ValueError("Unqualified color depth or transfer curve")
            if image.info.get("chromaticity") and "srgb" not in image.info:
                raise ValueError("Unqualified chromaticity without an ICC profile")
            image = image.convert("RGB")
    width, height = image.size
    with torch.inference_mode():
        if operation == "cutout":
            model = U2NET(3, 1).eval()
            model.load_state_dict(
                torch.load(Path(models) / "u2net.pth", map_location="cpu", weights_only=True)
            )
            pixels = np.asarray(image.resize((320, 320), Image.Resampling.BILINEAR)).astype(np.float32)
            pixels /= max(1, float(pixels.max()))
            pixels = (pixels - np.array([0.485, 0.456, 0.406], dtype=np.float32)) / np.array(
                [0.229, 0.224, 0.225], dtype=np.float32
            )
            prediction = model(torch.from_numpy(pixels.transpose(2, 0, 1)).unsqueeze(0))[0][0, 0]
            lo, hi = prediction.min(), prediction.max()
            prediction = (prediction - lo) / (hi - lo).clamp_min(1e-8)
            mask = Image.fromarray((prediction.numpy() * 255).round().astype(np.uint8)).resize(
                (width, height), Image.Resampling.LANCZOS
            )
            mask.save(root / "mask.png")
            if alpha is not None:
                mask = Image.fromarray(
                    (np.asarray(mask).astype(np.float32) * np.asarray(alpha) / 255).round().astype(np.uint8)
                )
            image.putalpha(mask)
            result = image
        else:
            scale = int(recipe.get("scale", 2)) if operation == "upscale" else 1
            strength = float(recipe.get("strength", 0.5))
            if scale not in (1, 2, 4) or not 0 <= strength <= 1 or width * height * scale**2 > 40000000:
                raise ValueError("Output exceeds 40 MP or invalid model parameters")
            model = SRVGGNetCompact(num_conv=32).eval()
            strong = torch.load(Path(models) / selected[0], map_location="cpu", weights_only=True)["params"]
            mild = torch.load(Path(models) / selected[1], map_location="cpu", weights_only=True)["params"]
            model.load_state_dict(
                {key: strength * strong[key] + (1 - strength) * mild[key] for key in strong}
            )
            del strong, mild
            result = Image.new("RGB", (width * scale, height * scale))
            # The 34 convolution layers need a 34-pixel halo to avoid tile seams.
            for y in range(0, height, 128):
                for x in range(0, width, 128):
                    right, bottom = min(width, x + 128), min(height, y + 128)
                    left_pad, top_pad = max(0, x - 36), max(0, y - 36)
                    patch = (
                        np.asarray(
                            image.crop((left_pad, top_pad, min(width, right + 36), min(height, bottom + 36)))
                        ).astype(np.float32)
                        / 255
                    )
                    tensor = torch.from_numpy(patch.transpose(2, 0, 1)).unsqueeze(0)
                    output = model(tensor)[0].clamp(0, 1).permute(1, 2, 0).numpy()
                    tile = Image.fromarray((output * 255).round().astype(np.uint8))
                    if scale != 4:
                        tile = tile.resize(
                            (tile.width * scale // 4, tile.height * scale // 4), Image.Resampling.LANCZOS
                        )
                    tile = tile.crop(
                        (
                            (x - left_pad) * scale,
                            (y - top_pad) * scale,
                            (right - left_pad) * scale,
                            (bottom - top_pad) * scale,
                        )
                    )
                    result.paste(tile, (x * scale, y * scale))
            if alpha is not None:
                result.putalpha(alpha.resize(result.size, Image.Resampling.LANCZOS))
        result.info.clear()
        result.save(root / "variant.png", exif=b"", icc_profile=None)
    return {
        "operation": operation,
        "models": {name: MODEL_FILES[name] for name in selected},
        "width": result.width,
        "height": result.height,
    }


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:])))
