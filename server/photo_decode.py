"""Create a small working raster inside a resource-limited offline child."""

import ctypes
import json
import os
from pathlib import Path
import resource
import signal
import sys


def working_image(path):
    from PIL import Image, ImageOps

    # The child has memory/CPU limits; compressed size is not a pixel-memory budget.
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(path) as source:
        if source.format not in ("JPEG", "PNG"):
            raise ValueError("Unsupported image")
        width, height, format = source.width, source.height, source.format.lower()
        orientation = source.getexif().get(274, 1)
        scale = min(1, (8000000 / (width * height)) ** 0.5)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        # JPEG can decode at 1/2, 1/4 or 1/8 resolution before allocating full pixels.
        source.draft("RGB", size)
        source.thumbnail(size, Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(source).convert(
            "RGBA" if ("A" in source.getbands() or "transparency" in source.info) else "RGB"
        )
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    return image, dict(width=width, height=height, format=format)


def run(directory, parent):
    from PIL import Image  # Load decoder libraries before restriction.
    from .sandbox import restrict

    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != int(parent):
        raise RuntimeError("Parent disappeared")
    restrict(
        directory,
        sys.executable,
        0,
        read_only=(str(Path(sys.prefix)), str(Path(__file__).parent)),
        network=False,
    )
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024**2, 64 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(Path(directory) / "original") as source:
        if source.width * source.height <= 8000000:
            return
    image, metadata = working_image(Path(directory) / "original")
    image.save(Path(directory) / "preview-source.png", format="PNG")
    (Path(directory) / "preview-source.json").write_text(json.dumps(metadata))


if __name__ == "__main__":
    run(*sys.argv[1:])
