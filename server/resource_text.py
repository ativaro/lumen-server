"""One bounded, read-only document capability and extractor for explicit AI sources."""

from pathlib import Path
import io
import json
import subprocess
import sys
import tempfile
import os
import signal
import base64
from collections import OrderedDict
from threading import Lock, BoundedSemaphore

from fastapi import HTTPException

TEXT_MIMES = {"text/plain", "text/markdown", "application/json", "text/csv"}
OFFICE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-word.document.macroEnabled.12": ".docm",
    "application/vnd.ms-powerpoint.presentation.macroEnabled.12": ".pptm",
    "application/vnd.ms-excel.sheet.macroEnabled.12": ".xlsm",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
}
OFFICE_SUFFIXES = set(OFFICE_MIMES.values())
MAX_TEXT = 60000
_cache = OrderedDict()
_cache_lock = Lock()
_cache_bytes = 0
_parser_slots = BoundedSemaphore(2)
MAX_CACHE_BYTES = 32 * 1024**2
ERRORS = {
    "password_required": "Diese Datei benötigt ein Öffnungspasswort. Der Dokumentleser hat keinen Zugriff auf dieses Passwort.",
    "resource_limit": "Die Verarbeitung hat ihr Ressourcenbudget erreicht. Die Datei ist damit nicht als beschädigt eingestuft.",
    "parser_unavailable": "Der benötigte Dokumentleser ist auf diesem Server nicht verfügbar.",
    "parse_failed": "Der Dokumentleser konnte diesen Inhalt nicht verarbeiten. Das ist kein Nachweis einer beschädigten Datei.",
    "no_content": "Es wurde kein lesbarer Text erkannt. Für PDF/Bilder kann Lumen mit page=1 die tatsächliche Seitenansicht prüfen.",
    "isolation_unavailable": "Die sichere Dokumentverarbeitung ist auf diesem Server nicht verfügbar. Der Leser startet nicht ohne Isolation.",
}


def failure(code):
    return HTTPException(422, ERRORS[code], headers={"X-Lumen-Document-Error": code})


def capability(row):
    suffix = Path(row.get("name", "")).suffix.lower()
    mime = row["mime"] or ""
    format = (
        "pdf"
        if mime == "application/pdf" or suffix == ".pdf"
        else (suffix if suffix in OFFICE_SUFFIXES else OFFICE_MIMES[mime]).lstrip(".")
        if suffix in OFFICE_SUFFIXES or mime in OFFICE_MIMES
        else "text"
        if mime.startswith("text/") or mime in TEXT_MIMES or suffix in {
            ".txt", ".md", ".markdown", ".csv", ".json", ".log", ".py", ".js", ".ts",
            ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".css",
        }
        else "image"
        if mime
        in {
            "image/jpeg",
            "image/png",
            "image/tiff",
            "image/webp",
            "image/bmp",
            "image/gif",
            "image/avif",
            "image/heic",
            "image/heif",
            "image/jxl",
        }
        or suffix
        in {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".bmp", ".avif", ".heic", ".heif", ".jxl"}
        else (suffix if suffix in OFFICE_SUFFIXES else OFFICE_MIMES.get(mime, "")).lstrip(".")
    )
    supported = bool(format)
    if not format and (mime in {"audio/wav", "audio/x-wav", "audio/wave"} or suffix == ".wav"):
        format = "wav"
    reason = "" if supported else "Für diesen Dateityp werden zunächst Dateidaten untersucht; ein Textinhalt ist damit noch nicht gelesen."
    if not format and suffix in {".doc", ".xls", ".ppt"}:
        reason = "Für dieses ältere binäre Officeformat fehlt auf dem Server ein isolierter Konverter. Moderne Office- und OpenDocument-Dateien werden direkt gelesen."
    limits = dict(characters=MAX_TEXT, source_bytes=512*1024**2, seconds=150, memory_bytes=1536 * 1024**2, paginated=True)
    return dict(
        supported=supported, inspectable=True, readable=None, format=format, limits=limits, reason=reason
    )


def cached(identity, offset, page, read):
    """Only pure extraction is cached; callers check current rights before and after every hit."""
    global _cache_bytes
    key = (*identity, offset, page)
    resume = None
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            value = json.loads(_cache[key][0])
            return {k: v for k, v in value.items() if k != "_resume"}
        for previous, (_, next_offset, bookmark) in _cache.items():
            if previous[:-2] == identity and previous[-1] is None and next_offset == offset:
                resume = bookmark
                break
    value = read(resume)
    raw = json.dumps(value, ensure_ascii=False).encode()
    with _cache_lock:
        old = _cache.pop(key, None)
        _cache_bytes -= len(old[0]) if old else 0
        if len(raw) <= MAX_CACHE_BYTES:
            _cache[key] = (raw, value.get("next_offset"), value.get("_resume"))
            _cache_bytes += len(raw)
        while _cache_bytes > MAX_CACHE_BYTES or len(_cache) > 128:
            _, evicted = _cache.popitem(last=False)
            _cache_bytes -= len(evicted[0])
    return {k: v for k, v in value.items() if k != "_resume"}


def read_portion(stream, format, offset=0, *, page=None, resume=None):
    if not _parser_slots.acquire(blocking=False):
        raise HTTPException(503, "Der Dokumentleser ist beschäftigt. Bitte den Leseaufruf gleich erneut versuchen.")
    try:
        return _read_portion(stream, format, offset, page=page, resume=resume)
    finally:
        _parser_slots.release()


def _read_portion(stream, format, offset=0, *, page=None, resume=None):
    """Keep originals on disk and return one resumable, bounded text portion."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise HTTPException(422, "Ungültiger Leseabschnitt.")
    if page is not None and (type(page) is not int or page < 1 or offset or format not in ("pdf", "image")):
        raise HTTPException(422, "Seitenansichten benötigen PDF/Bild, page ab 1 und offset 0.")
    if resume is not None and (
        format != "pdf"
        or set(resume) != {"page", "base"}
        or any(type(v) is not int or v < 0 for v in resume.values())
        or resume["base"] > offset
    ):
        raise HTTPException(422, "Ungültige interne Lesefortsetzung.")
    if format not in {"text", "pdf", "image", "wav", *(v[1:] for v in OFFICE_SUFFIXES)}:
        raise HTTPException(422, "Dieser Dateityp ist nicht als Textquelle unterstützt.")
    try:
        descriptor = stream.fileno()
    except (AttributeError, io.UnsupportedOperation):
        with tempfile.TemporaryFile() as pinned:
            stream.seek(0)
            while block := stream.read(1024**2):
                pinned.write(block)
            pinned.flush()
            return _read_portion(pinned, format, offset, page=page, resume=resume)
    try:
        with tempfile.TemporaryDirectory(prefix="lumen-reader-") as root, tempfile.TemporaryFile() as output:
            with subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("resource_portion_worker.py")),
                    str(descriptor),
                    format,
                    str(offset),
                    root,
                    str(page) if page is not None else "-",
                    json.dumps(resume or {}),
                    str(os.getpid()),
                ],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                pass_fds=(descriptor,),
                env={"LANG": "C.UTF-8"},
                start_new_session=True,
            ) as result:
                try:
                    result.wait(timeout=150)
                except BaseException:
                    os.killpg(result.pid, signal.SIGKILL)
                    result.wait()
                    raise
            output.seek(0)
            raw = output.read(300001)
        if result.returncode < 0:
            raise failure("resource_limit")
        if result.returncode or len(raw) > 300000:
            raise ValueError("Parser resource budget or invalid document")
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Invalid reader response")
        if value.get("error") in ERRORS:
            raise failure(value["error"])
        text, cursor = value["text"], value["next_offset"]
        if (
            not isinstance(text, str)
            or len(text) > MAX_TEXT
            or "\0" in text
            or (
                cursor is not None
                and (type(cursor) is not int or cursor != offset + len(text) or cursor <= offset)
            )
        ):
            raise ValueError("Invalid portion")
        result = dict(
            text=text,
            next_offset=cursor,
            truncated=cursor is not None,
            blocks=value.get("blocks", []),
            coverage=value.get("coverage", {}),
        )
        if value.get("_resume") is not None:
            result["_resume"] = value["_resume"]
        if "_image" in value:
            item = value["_image"]
            pixels = base64.b64decode(item["data"], validate=True)
            if (
                page is None
                or item["mime_type"] != "image/jpeg"
                or not pixels.startswith(b"\xff\xd8")
                or len(pixels) > 90_000
            ):
                raise ValueError("Invalid page image")
            result["_image"] = item
        return result
    except subprocess.TimeoutExpired:
        raise failure("resource_limit") from None
    except OSError:
        raise failure("parser_unavailable") from None
    except (ValueError, KeyError, TypeError):
        raise failure("parse_failed") from None


def extract(data, format):
    """Compatibility for bounded snapshot callers; interactive reads use portions."""
    if format == "text" and not data:
        return ""
    value = read_portion(io.BytesIO(data), format)
    if value["truncated"]:
        raise HTTPException(422, "Für diese Quelle bitte abschnittsweises Lesen verwenden.")
    return value["text"]
