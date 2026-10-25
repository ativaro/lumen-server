"""Files PDF export, using the already shipped Compose PDF core and fixed local OCR."""

import math
import os
from pathlib import Path
import sys
from .lumen_pdf import Document, Name, PDFError, Writer, integer, serialize


def signature(path):
    info = Path(path).stat()
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def raster_page(writer, image, width, height):
    from PySide6.QtGui import QImage
    from .lumen_pdf import MAX_STREAM

    if image.width() * image.height() * 3 > MAX_STREAM:
        raise PDFError("Raster-PDF-Seite zu groß; niedrigere Auflösung wählen.")
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    stride = image.bytesPerLine()
    raw = bytes(image.constBits())
    pixels = b"".join(raw[y * stride : y * stride + image.width() * 3] for y in range(image.height()))
    reference = writer.stream(
        pixels,
        Type=Name("XObject"),
        Subtype=Name("Image"),
        Width=image.width(),
        Height=image.height(),
        ColorSpace=Name("DeviceRGB"),
        BitsPerComponent=8,
    )
    content = b"q " + serialize(width) + b" 0 0 " + serialize(height) + b" 0 0 cm /LumenImage Do Q\n"
    return writer.add_page(width, height, content, {"XObject": {"LumenImage": reference}})


def ocr_text(text_writer, page, image, dpi):
    import csv
    import io
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory(prefix="lumen-pdf-ocr-") as folder:
        path = Path(folder) / "ocr.png"
        if not image.save(str(path), "PNG"):
            raise PDFError("OCR-Bild konnte nicht gespeichert werden.")
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).parents[1] / "resource_portion_worker.py"),
                    "ocr",
                    folder,
                    str(os.getpid()),
                    "tsv",
                ],
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=120,
                check=True,
                env={"LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1"},
            )
            output.seek(0)
            recognized = output.read(4 * 1024**2 + 1)
        if len(recognized) > 4 * 1024**2:
            raise PDFError("OCR-Ergebnis zu groß.")
        for row in csv.DictReader(io.StringIO(recognized.decode("utf-8")), delimiter="\t"):
            if row["level"] != "5" or not row["text"].strip():
                continue
            x, y, w, h = [int(row[k]) * 72 / dpi for k in ("left", "top", "width", "height")]
            if (
                min(x, y) < 0
                or w <= 0
                or h <= 0
                or x + w > page["MediaBox"][2] + 1
                or y + h > page["MediaBox"][3] + 1
            ):
                raise PDFError("Ungültige OCR-Textposition.")
            text_writer.box(
                page,
                [x, y, x + w, y + h + 2],
                [row["text"]],
                [dict(size=max(1, h * 0.85))],
                min_scale=0.1,
                invisible=True,
            )


def export(pages, target, dpi=200, ocr=False, progress=lambda _: None):
    """Copy/reorder/rotate pages; rasterize selected redactions into new objects."""
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QColor, QPainter
    from .lumen_pdf_page import Page

    if not isinstance(pages, list) or not 1 <= len(pages) <= 2000 or dpi not in (150, 200, 300):
        raise PDFError("Ungültige Seitenauswahl oder Qualität.")
    target = Path(target).absolute()
    if os.path.lexists(target):
        raise FileExistsError("Die PDF-Zieldatei existiert bereits.")
    writer = Writer()
    documents = {}
    stamps = {}
    from .lumen_pdf_text import TextWriter

    text_writer = TextWriter(writer) if ocr else None
    # Unchanged pages may share an unused resource containing redacted text.
    # Until resource pruning exists, any redaction rebuilds the entire export.
    rasterize = any(item.get("boxes") for item in pages)
    for position, item in enumerate(pages):
        progress(f"Seite {position + 1} von {len(pages)}")
        path = Path(item["path"]).absolute()
        if path.is_symlink() or not path.is_file() or path == target:
            raise PDFError("PDF-Original unverändert lassen; neue Zieldatei wählen.")
        stamp = signature(path)
        if stamp != item["stamp"]:
            raise PDFError("PDF-Quelle wurde verändert.")
        if path not in documents:
            documents[path] = Document(path)
            stamps[path] = stamp
        document = documents[path]
        index = integer(item["page"], 0, len(document) - 1)
        rotation = item.get("rotation", 0)
        if type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise PDFError("Ungültige PDF-Drehung.")
        boxes = item.get("boxes", [])
        if not isinstance(boxes, list) or len(boxes) > 10000:
            raise PDFError("Ungültige PDF-Schwärzungsbereiche.")
        for box in boxes:
            if (
                not isinstance(box, list)
                or len(box) != 4
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1 for v in box)
                or box[0] >= box[2]
                or box[1] >= box[3]
            ):
                raise PDFError("Ungültiger PDF-Schwärzungsbereich.")
        page = Page(document, index, rotation) if rasterize or ocr else None
        recognize = ocr and (rasterize or not page.text().strip())
        if rasterize or recognize:
            image = page.render(dpi / 72)
            painter = QPainter(image)
            try:
                for x0, y0, x1, y1 in boxes:
                    left, top = math.floor(x0 * image.width()), math.floor(y0 * image.height())
                    right, bottom = math.ceil(x1 * image.width()), math.ceil(y1 * image.height())
                    painter.fillRect(QRect(left, top, right - left, bottom - top), QColor("black"))
            finally:
                painter.end()
            output_page = raster_page(writer, image, page.width, page.height)
            if recognize:
                ocr_text(text_writer, output_page, image, dpi)
        else:
            writer.copy_page(document, index, rotation)
    if text_writer:
        text_writer.finalize()
    # Validate and serialize before the final source check, then publish atomically.
    data = writer.bytes()
    check = Document(data)
    if len(check) != len(pages):
        raise PDFError("PDF-Exportprüfung fehlgeschlagen.")
    for path, stamp in stamps.items():
        if signature(path) != stamp:
            raise PDFError("PDF-Quelle während des Exports verändert.")
    return writer.save(target)
