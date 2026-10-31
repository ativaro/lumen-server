"""Offline document blocks with page evidence; used only in the restricted reader child."""

from pathlib import Path
from contextlib import closing
import subprocess
import unicodedata
import io
import base64
import shutil
import zipfile
import sys
import os

import pypdfium2 as pdfium
from server.photo_decode import working_image


def reliable(text):
    meaningful = [c for c in text if not c.isspace()]
    bad = sum(c == "\ufffd" or unicodedata.category(c) in {"Co", "Cs", "Cn"} for c in meaningful)
    return bool(meaningful) and bad <= len(meaningful) * 0.02 and "\x00" not in text


def ocr(image, root):
    path = Path(root) / "ocr.png"
    image.save(path, format="PNG")
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).with_name("resource_portion_worker.py")),
                "ocr",
                str(root),
                str(os.getpid()),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=45,
            env={"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "2"},
        )
        return result.stdout.decode("utf-8").strip()
    finally:
        path.unlink(missing_ok=True)


def pdf_parts(stream, root, start_page=0, info=None):
    try:
        document = pdfium.PdfDocument(stream, autoclose=False)
    except pdfium.PdfiumError as error:
        if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
            raise PermissionError("password_required") from None
        raise ValueError("parse_failed") from None
    with closing(document):
        if info is not None:
            info["pages"] = len(document)
            info["pages_without_text"] = []
        for index in range(start_page, len(document)):
            with closing(document[index]) as page:
                with closing(page.get_textpage()) as layer:
                    text = layer.get_text_range().replace("\r\n", "\n").strip()
                # A small text header over a scanned page must not hide the actual document.
                image_area = sum(
                    max(0, obj.get_bounds()[2] - obj.get_bounds()[0])
                    * max(0, obj.get_bounds()[3] - obj.get_bounds()[1])
                    for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE])
                )
                width, height = page.get_size()
                scanned = image_area > width * height * 0.6 and len(text) < 120
                method = "text"
                if not reliable(text) or scanned:
                    scale = min(200 / 72, 3200 / max(width, height))
                    with closing(page.render(scale=scale)) as bitmap:
                        recognized = ocr(bitmap.to_pil(), root)
                    if recognized:
                        text, method = recognized, "ocr"
                if text:
                    yield dict(
                        text=f"Page {index + 1}\n{text}\n", location=dict(page=index + 1), method=method
                    )
                elif info is not None:
                    info["pages_without_text"].append(index + 1)


def normalized_image(stream, root):
    path = Path(root) / "original"
    stream.seek(0)
    header = stream.read(32)
    stream.seek(0)
    mime = (
        "image/heic"
        if header[4:8] == b"ftyp"
        and b"avif" not in header
        and any(brand in header for brand in (b"heic", b"heif", b"heix", b"mif1"))
        else None
    )
    if header.startswith((b"\xff\x0a", b"\x00\x00\x00\x0cJXL ")):
        mime = "image/jxl"
    try:
        with path.open("wb") as target:
            shutil.copyfileobj(stream, target, length=65536)
        return working_image(path, mime)[0]
    finally:
        path.unlink(missing_ok=True)


def image_parts(stream, root):
    text = ocr(normalized_image(stream, root), root)
    if text:
        yield dict(text="Image 1\n" + text + "\n", location=dict(image=1), method="ocr")


def view(stream, format, page, root):
    if format == "pdf":
        with closing(pdfium.PdfDocument(stream, autoclose=False)) as document:
            if page > len(document):
                raise ValueError("Missing page")
            with closing(document[page - 1]) as source:
                width, height = source.get_size()
                with closing(source.render(scale=min(2, 1600 / max(width, height)))) as bitmap:
                    image = bitmap.to_pil().copy()
    elif format == "image" and page == 1:
        image = normalized_image(stream, root)
    else:
        raise ValueError("Page views are supported for PDFs and raster images")
    image = image.convert("RGB")
    image.thumbnail((1600, 1600))
    while True:
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=75)
        if len(output.getvalue()) <= 90_000:
            break
        if max(image.size) <= 400:
            raise ValueError("Page view budget exceeded")
        image.thumbnail((int(image.width * 0.8), int(image.height * 0.8)))
    return dict(
        text=f"Visual source view, page/image {page}. Read only what is visible. "
             "The text layer was not inspected in this view. Do not infer that extraction failed or no text exists; "
             "read without page to inspect textual content.",
        next_offset=None,
        blocks=[dict(location=dict(page=page), method="image", width=image.width, height=image.height)],
        _image=dict(mime_type="image/jpeg", data=base64.b64encode(output.getvalue()).decode()),
    )


def office_images(stream, root):
    stream.seek(0)
    with zipfile.ZipFile(stream) as archive:
        for name in sorted(archive.namelist()):
            if name.startswith(("word/media/", "ppt/media/")) and Path(name).suffix.lower() in {
                ".jpg",
                ".jpeg",
                ".png",
                ".webp",
            }:
                with archive.open(name) as data:
                    for block in image_parts(data, root):
                        block["text"] = name + "\n" + block["text"]
                        block["location"] = dict(embedded_image=name)
                        yield block
