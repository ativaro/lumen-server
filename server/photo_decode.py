"""Create a small working raster inside a resource-limited offline child."""

import ctypes
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys


def working_image(path, mime=None):
    from PIL import Image, ImageOps, ImageCms
    from .photo_formats import RAW_MIMES, ALIASES

    mime = ALIASES.get(mime, mime)
    if mime in RAW_MIMES:
        import rawpy
        with rawpy.imread(str(path)) as raw:
            width, height = raw.sizes.width, raw.sizes.height
            # LibRaw applies camera orientation and converts its working RGB to sRGB.
            pixels = raw.postprocess(half_size=True, output_bps=8, use_camera_wb=True,
                                     output_color=rawpy.ColorSpace.sRGB)
            image = Image.fromarray(pixels)
            if (image.width > image.height) != (width > height):
                width, height = height, width
            image.thumbnail((2828, 2828), Image.Resampling.LANCZOS)
            return image, dict(width=width, height=height, format="raw")

    if mime in ("image/heic", "image/heif"):
        import pillow_heif
        pillow_heif.register_heif_opener()
    source_path = path
    if mime == "image/jxl":
        source_path = Path(path).with_name("jxl-source.png")
        subprocess.run(["/usr/bin/djxl", str(path), str(source_path), "--num_threads=2", "--bits_per_sample=8"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=60)

    # The child has memory/CPU limits; compressed size is not a pixel-memory budget.
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(source_path) as source:
        if source.format not in ("JPEG", "PNG", "GIF", "BMP", "TIFF", "WEBP", "HEIF", "AVIF", "JPEGXL", "JXL"):
            raise ValueError("Unsupported image")
        width, height, format = source.width, source.height, source.format.lower()
        if mime == "image/jxl" or format == "jpegxl":
            format = "jxl"
        orientation = source.getexif().get(274, 1)
        scale = min(1, (8000000 / (width * height)) ** 0.5)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        # JPEG can decode at 1/2, 1/4 or 1/8 resolution before allocating full pixels.
        source.draft("RGB", size)
        source.thumbnail(size, Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(source).convert(
            "RGBA" if ("A" in source.getbands() or "transparency" in source.info) else "RGB"
        )
        if profile := source.info.get("icc_profile"):
            import io
            image = ImageCms.profileToProfile(image, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                                              ImageCms.createProfile("sRGB"), outputMode=image.mode)
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    return image, dict(width=width, height=height, format=format)


def run(directory, parent, mime=None):
    from PIL import Image  # Load decoder libraries before restriction.
    from .sandbox import restrict
    # Load native codec libraries before dropping filesystem/network access.
    if mime in ("image/heic", "image/heif"):
        import pillow_heif
        pillow_heif.register_heif_opener()
    from .photo_formats import RAW_MIMES
    if mime in RAW_MIMES:
        import rawpy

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
    if mime not in RAW_MIMES and mime != "image/jxl":
        with Image.open(Path(directory) / "original") as source:
            if source.format in ("JPEG", "PNG") and source.width * source.height <= 8000000:
                return
    image, metadata = working_image(Path(directory) / "original", mime)
    image.save(Path(directory) / "preview-source.png", format="PNG")
    (Path(directory) / "preview-source.json").write_text(json.dumps(metadata))


if __name__ == "__main__":
    run(*sys.argv[1:])
