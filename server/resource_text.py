"""One bounded, read-only document capability and extractor for explicit AI sources."""
from pathlib import Path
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
    maximum = 10*1024**2 if format == 'pdf' else 64*1024**2 if format in {v[1:] for v in OFFICE_SUFFIXES} else MAX_TEXT
    reason = '' if format else 'Dieser Dateityp ist nicht als Textquelle unterstützt.'
    if row['size'] > maximum:
        reason = 'Die Datei überschreitet die Lesegrenze für dieses Format.'
    limits=dict(bytes=maximum, characters=MAX_TEXT)
    if format == 'pdf':limits.update(pages=100,seconds=8,memory_bytes=512*1024**2)
    elif '.'+format in OFFICE_SUFFIXES:limits.update(zip_entries=10000,xml_part_bytes=8*1024**2,xml_total_bytes=32*1024**2,seconds=8,memory_bytes=384*1024**2)
    return dict(supported=bool(format) and not reason, readable=None, format=format, limits=limits, reason=reason)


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
