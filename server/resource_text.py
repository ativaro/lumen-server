"""One bounded, read-only document capability and extractor for explicit AI sources."""
from pathlib import Path
import io
import json
import subprocess
import sys
import tempfile

from fastapi import HTTPException

TEXT_MIMES = {'text/plain', 'text/markdown', 'application/json', 'text/csv'}
OFFICE_MIMES = {
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation': '.pptx',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': '.xlsx',
    'application/vnd.ms-word.document.macroEnabled.12': '.docm',
    'application/vnd.ms-powerpoint.presentation.macroEnabled.12': '.pptm',
    'application/vnd.ms-excel.sheet.macroEnabled.12': '.xlsm',
}
OFFICE_SUFFIXES = set(OFFICE_MIMES.values())
MAX_TEXT = 60000


def capability(row):
    suffix = Path(row.get('name', '')).suffix.lower()
    mime = row['mime']
    format = 'pdf' if mime == 'application/pdf' or suffix == '.pdf' else 'text' if mime in TEXT_MIMES else (suffix if suffix in OFFICE_SUFFIXES else OFFICE_MIMES.get(mime, '')).lstrip('.')
    reason = '' if format else 'Dieser Dateityp ist nicht als Textquelle unterstützt.'
    limits=dict(characters=MAX_TEXT, seconds=8, memory_bytes=512*1024**2, paginated=True)
    return dict(supported=bool(format) and not reason, readable=None, format=format, limits=limits, reason=reason)


def read_portion(stream, format, offset=0):
    """Keep originals on disk and return one resumable, bounded text portion."""
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise HTTPException(422, 'Ungültiger Leseabschnitt.')
    if format not in {'text', 'pdf', *(v[1:] for v in OFFICE_SUFFIXES)}:
        raise HTTPException(422, 'Dieser Dateityp ist nicht als Textquelle unterstützt.')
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
                [sys.executable, '-I', str(Path(__file__).with_name('resource_portion_worker.py')), str(descriptor), format, str(offset)],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                pass_fds=(descriptor,), timeout=8, env={'LANG': 'C.UTF-8'},
            )
            output.seek(0)
            raw = output.read(300001)
        if result.returncode or len(raw) > 300000:
            raise ValueError('Parser resource budget or invalid document')
        value = json.loads(raw)
        text, cursor = value['text'], value['next_offset']
        if not isinstance(text, str) or len(text) > MAX_TEXT or '\0' in text or (cursor is not None and (type(cursor) is not int or cursor != offset + len(text) or cursor <= offset)):
            raise ValueError('Invalid portion')
        return dict(text=text, next_offset=cursor, truncated=cursor is not None)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise HTTPException(422, 'Dieser Abschnitt konnte nicht gelesen werden. Die Datei ist ungültig, verschlüsselt oder die Verarbeitung benötigt mehr Arbeitsspeicher beziehungsweise Zeit.') from None


def extract(data, format):
    if format == 'text':
        try:
            text = data.decode('utf-8')
        except UnicodeError:
            raise HTTPException(422, 'Die Datei enthält keinen lesbaren UTF-8-Text.') from None
    elif format == 'pdf':
        from .code_pdf import extract as pdf_text
        text = pdf_text(data, citations=True)
    elif '.'+format in OFFICE_SUFFIXES:
        try:
            with tempfile.TemporaryFile() as output:
                result = subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('resource_text_worker.py')), format],
                                        input=data, stdout=output, stderr=subprocess.DEVNULL, timeout=8,
                                        env={'LANG': 'C.UTF-8'})
                output.seek(0); raw = output.read(240001)
            if result.returncode or len(raw) > 240000:
                raise ValueError('Office rejected')
            text = raw.decode('utf-8')
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise HTTPException(422, 'Office-Quelle nicht lesbar. Höchstens 64 MB Archiv, 8 MB je XML-Teil, 32 MB XML und 60.000 Textzeichen; keine verschlüsselte Datei oder XML-Entitäten.') from None
    else:
        raise HTTPException(422, 'Dieser Dateityp ist nicht als Textquelle unterstützt.')
    if len(text) > MAX_TEXT:
        raise HTTPException(413, 'Maximal 60.000 Zeichen pro Quelle.')
    if '\0' in text:
        raise HTTPException(422, 'Die Quelle enthält nicht unterstützte Steuerzeichen.')
    if format != 'text' and not text.strip():
        raise HTTPException(422, 'Die Quelle hat keine lesbare Textebene.')
    return text
