"""Create a small working raster inside a resource-limited offline child."""

import ctypes
import json
import os
from pathlib import Path
import resource
import signal
import sys


def working_image(path, mime=None, *, editing=False):
    from PIL import Image, ImageOps, ImageCms
    from .photo_formats import RAW_MIMES, ALIASES
    from .photo_exec import run_codec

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

    source_path = path
    if mime in ("image/heic", "image/heif"):
        source_path = Path(path).with_name("heif-source.png")
        run_codec(["/usr/bin/convert", "-limit", "memory", "512MiB", "-limit", "map", "0",
                        "-limit", "disk", "0", "-limit", "thread", "2",
                        "heic:" + str(path) + "[0]", "-auto-orient", *(["-colorspace", "sRGB"] if editing else []),
                        "-depth", "8", str(source_path)], Path(path).parent, 60)
    if mime == "image/jxl":
        source_path = Path(path).with_name("jxl-source.png")
        run_codec(["/usr/bin/djxl", str(path), str(source_path), "--num_threads=2", "--bits_per_sample=8"], Path(path).parent, 60)

    # The child has memory/CPU limits; compressed size is not a pixel-memory budget.
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(source_path) as source:
        if source.format not in ("JPEG", "PNG", "GIF", "BMP", "TIFF", "WEBP", "HEIF", "AVIF", "JPEGXL", "JXL"):
            raise ValueError("Unsupported image")
        if editing and not source.info.get("icc_profile"):
            if source.info.get("gamma", 0.45455) not in (0.45455, 0.4545):
                raise ValueError("Unqualified transfer curve")
            if source.info.get("chromaticity") and "srgb" not in source.info:
                # Only our explicit HEIF→sRGB codec output may use canonical unprofiled primaries.
                standard = (0.3127, 0.329, 0.64, 0.33, 0.3, 0.6, 0.15, 0.06)
                if mime not in ("image/heic", "image/heif") or tuple(source.info["chromaticity"]) != standard:
                    raise ValueError("Unqualified color primaries")
        width, height, format = source.width, source.height, source.format.lower()
        if mime == "image/jxl" or format == "jpegxl":
            format = "jxl"
        if mime in ("image/heic", "image/heif"):
            format = "heif"
        orientation = source.getexif().get(274, 1)
        scale = min(1, (8000000 / (width * height)) ** 0.5)
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        # JPEG can decode at 1/2, 1/4 or 1/8 resolution before allocating full pixels.
        source.draft("RGB", size)
        image = source
        if source.mode.startswith('I;16'):
            image = source.convert('F').point(lambda value: value / 257).convert('L')
        image.thumbnail(size, Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(image)
        mode = "RGBA" if ("A" in source.getbands() or "transparency" in source.info) else "RGB"
        if profile := source.info.get("icc_profile"):
            import io
            if image.mode == 'P':
                image = image.convert(mode)
            alpha = image.getchannel('A') if 'A' in image.getbands() else None
            if image.mode == 'LA':
                image = image.getchannel('L')
            image = ImageCms.profileToProfile(image, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                                              ImageCms.createProfile("sRGB"), outputMode='RGB')
            if alpha is not None:
                image.putalpha(alpha)
        else:
            image = image.convert(mode)
    if orientation in (5, 6, 7, 8):
        width, height = height, width
    return image, dict(width=width, height=height, format=format)


def run(directory, parent, mime=None, mode="preview"):
    from PIL import Image  # Load decoder libraries before restriction.
    if mode == "delivery":
        __import__("PIL.WebPImagePlugin")  # Load the installed encoder before sandboxing.
    from .sandbox import restrict
    # Load native codec libraries before dropping filesystem/network access.
    from .photo_formats import RAW_MIMES, ALIASES
    mime = ALIASES.get(mime, mime)
    if mime in RAW_MIMES:
        __import__("rawpy")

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
    # Native HEIF/JXL decoders emit full pixels before the bounded working raster.
    resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    Image.MAX_IMAGE_PIXELS = None
    if mode == "delivery":
        for kind in ("thumbnail", "preview"):
            with Image.open(Path(directory) / (kind + ".jpg")) as source:
                source.convert("RGB").save(Path(directory) / (kind + ".webp"), format="WEBP", quality=84, method=4)
        return
    if mode not in ("preview", "edit"):
        raise ValueError("Unsupported working raster")
    if mode == "preview" and mime not in RAW_MIMES and mime not in ("image/jxl", "image/heic", "image/heif"):
        with Image.open(Path(directory) / "original") as source:
            if source.format in ("JPEG", "PNG") and source.width * source.height <= 8000000:
                return
    image, metadata = working_image(Path(directory) / "original", mime, editing=mode == "edit")
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024**2, 64 * 1024**2))
    stem = "edit-source" if mode == "edit" else "preview-source"
    if mode == "edit":
        image.info.clear()  # Pixels are already sRGB; the new PNG must not inherit source EXIF/ICC tags.
    image.save(Path(directory) / (stem + ".png"), format="PNG")
    (Path(directory) / (stem + ".json")).write_text(json.dumps(metadata))


if __name__ == "__main__":
    run(*sys.argv[1:])
