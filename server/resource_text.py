"""One bounded, read-only document capability and extractor for explicit AI sources."""

from pathlib import Path
import io
import json
import subprocess
import sys
import tempfile

from fastapi import HTTPException

from .document_errors import MESSAGES, failure_message

TEXT_MIMES = {"text/plain", "text/markdown", "application/json", "text/csv"}
OFFICE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-word.document.macroEnabled.12": ".docm",
    "application/vnd.ms-powerpoint.presentation.macroEnabled.12": ".pptm",
    "application/vnd.ms-excel.sheet.macroEnabled.12": ".xlsm",
}
OFFICE_SUFFIXES = set(OFFICE_MIMES.values())
MAX_TEXT = 60000


def capability(row):
    suffix = Path(row.get("name", "")).suffix.lower()
    mime = row["mime"]
    format = (
        "pdf"
        if mime == "application/pdf" or suffix == ".pdf"
        else "text"
        if mime in TEXT_MIMES
        else (suffix if suffix in OFFICE_SUFFIXES else OFFICE_MIMES.get(mime, "")).lstrip(".")
    )
    reason = "" if format else "Dieser Dateityp ist nicht als Textquelle unterstützt."
    limits = dict(characters=MAX_TEXT, seconds=8, memory_bytes=512 * 1024**2, paginated=True)
    return dict(
        supported=bool(format) and not reason, readable=None, format=format, limits=limits, reason=reason
    )


def read_portion(stream, format, offset=0):
    """Keep originals on disk and return one resumable, bounded text portion."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise HTTPException(422, "Ungültiger Leseabschnitt.")
    if format not in {"text", "pdf", *(v[1:] for v in OFFICE_SUFFIXES)}:
        raise HTTPException(422, "Dieser Dateityp ist nicht als Textquelle unterstützt.")
    try:
        descriptor = stream.fileno()
    except (AttributeError, io.UnsupportedOperation):
        with tempfile.TemporaryFile() as pinned:
            stream.seek(0)
            while block := stream.read(1024**2):
                pinned.write(block)
            pinned.flush()
            return read_portion(pinned, format, offset)
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(Path(__file__).with_name("resource_portion_worker.py")),
                    str(descriptor),
                    format,
                    str(offset),
                ],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.DEVNULL,
                pass_fds=(descriptor,),
                timeout=8,
                env={"LANG": "C.UTF-8"},
            )
            output.seek(0)
            raw = output.read(300001)
        if len(raw) > 300000:
            raise HTTPException(422, MESSAGES["budget"])
        if result.returncode:
            raise HTTPException(422, failure_message(raw, result.returncode))
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("Invalid portion")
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
        return dict(text=text, next_offset=cursor, truncated=cursor is not None)
    except subprocess.TimeoutExpired:
        raise HTTPException(422, MESSAGES["budget"]) from None
    except OSError:
        raise HTTPException(422, MESSAGES["unavailable"]) from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, MESSAGES["parser_error"]) from None


def extract(data, format):
    """Compatibility for bounded snapshot callers; interactive reads use portions."""
    if format == "text" and not data:
        return ""
    value = read_portion(io.BytesIO(data), format)
    if value["truncated"]:
        raise HTTPException(422, "Für diese Quelle bitte abschnittsweises Lesen verwenden.")
    return value["text"]
