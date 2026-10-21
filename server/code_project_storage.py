"""Bounded text snapshots; durable content uses the existing encrypted object store."""
import hashlib
import io
import json
from pathlib import PurePosixPath
from uuid import UUID, uuid5
from fastapi import HTTPException

MAX_FILE = 512 * 1024
MAX_FILES = 256
MAX_TOTAL = 8 * 1024 * 1024


def path(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\\' in value or any(ord(c) < 32 for c in value)):
        raise HTTPException(422, 'Ungültiger Projekt-Dateiname.')
    parts = PurePosixPath(value).parts
    if (value.startswith('/') or '/'.join(parts) != value or len(parts) > 16
            or any(p in ('.', '..', '.git', '.ssh', '.aws', '.gitmodules', '.gitattributes')
                   or p.startswith('.env') or p.endswith(('.pem', '.key')) for p in parts)):
        raise HTTPException(422, 'Diese Datei gehört nicht zum freigegebenen Coding-Umfang.')
    try: value.encode('utf-8')
    except UnicodeError: raise HTTPException(422, 'Dateinamen benötigen gültiges UTF-8.') from None
    if any(len(part.encode('utf-8')) > 255 for part in parts):
        raise HTTPException(422, 'Dateinamen benötigen höchstens 255 UTF-8-Bytes je Bestandteil.')
    return parts


def encode(files):
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise HTTPException(413, 'Höchstens 256 Textdateien pro Code-Projekt.')
    total = 0
    for name, text in files.items():
        parts = path(name)
        if any('/'.join(parts[:i]) in files for i in range(1, len(parts))):
            raise HTTPException(422, 'Eine Projektdatei kann nicht zugleich ein Ordner sein.')
        try: size = len(text.encode('utf-8')) if isinstance(text, str) else MAX_FILE + 1
        except UnicodeError: raise HTTPException(422, 'Projektdateien benötigen gültiges UTF-8.') from None
        if not isinstance(text, str) or '\x00' in text or size > MAX_FILE:
            raise HTTPException(413, 'Projektdateien benötigen UTF-8-Text mit höchstens 512 KiB.')
        total += size
        if total > MAX_TOTAL:
            raise HTTPException(413, 'Das Code-Projekt überschreitet 8 MiB.')
    raw = json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > MAX_TOTAL:
        raise HTTPException(413, 'Das Code-Projekt überschreitet 8 MiB.')
    return raw


def decode(raw):
    if len(raw) > MAX_TOTAL:
        raise HTTPException(413, 'Das Code-Projekt überschreitet 8 MiB.')
    try:
        files = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(409, 'Die gespeicherte Code-Fassung ist beschädigt.') from None
    encode(files)
    return files


def store(entry_id, files):
    from .storage import Objects, dedicated, target
    raw = encode(files)
    digest = hashlib.sha256(raw).hexdigest()
    destination = dedicated(target(category='app_data'))
    key = str(uuid5(UUID(str(entry_id)), 'coding:' + digest))
    Objects(destination).put(key, io.BytesIO(raw), encrypt=True)
    return dict(storage_target=destination['id'], object_key=key, size=len(raw), sha256=digest)


def load(snapshot):
    from .storage import Objects, dedicated, target
    if (set(snapshot) != {'storage_target', 'object_key', 'size', 'sha256'}
            or type(snapshot['size']) is not int or not 0 <= snapshot['size'] <= MAX_TOTAL):
        raise HTTPException(409, 'Ungültige Code-Speicherreferenz.')
    with Objects(dedicated(target(snapshot['storage_target']))).open(snapshot['object_key']) as source:
        raw = source.read(snapshot['size'] + 1)
    if len(raw) != snapshot['size'] or hashlib.sha256(raw).hexdigest() != snapshot['sha256']:
        raise HTTPException(409, 'Die gespeicherte Code-Fassung konnte nicht verifiziert werden.')
    return decode(raw)
