"""Bounded thumbnail batches with fresh authority before every emitted chunk."""
import hashlib
import json
import secrets
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import BoundedSemaphore, Lock

from fastapi import HTTPException

from .auth import current_user
from .db import connection
from .files import _read_file
from .file_ranges import _Response
from .photo_formats import MIMES
from .storage import Objects, target

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='photo-read')
_slots = BoundedSemaphore(4)
MAX_BYTES = 2 * 1024 * 1024
CHUNK_BYTES = 127 * 1024  # Leave room for the MIME header within the 128 KiB recheck boundary.
FIELDS = ('id','family','version','revision','purpose','author_id','data_owner','mime',
          'current','trashed','size','sha256','storage_target','storage_key','saved_from')


def snapshot(ids, user):
    with connection(user['id']) as db:
        # Keep primary-key probes lateral so RLS never scans unrelated catalogue rows.
        found = db.execute("""SELECT p.file_id AS id,current_role AS role,lumen_uid()::text AS actor,
            row_to_json(original) AS original,row_to_json(variant) AS variant,
            lumen_photo_contains(original.data_owner,original.folder_id) AS allowed,
            ARRAY(SELECT id FROM lumen_file_task_bindings(original.id)) AS original_tasks,
            ARRAY(SELECT id FROM lumen_file_task_bindings(variant.id)) AS variant_tasks
            FROM photos p JOIN LATERAL (SELECT * FROM files WHERE id=p.file_id LIMIT 1) original ON true
            JOIN LATERAL (SELECT * FROM files WHERE id=p.thumbnail_id LIMIT 1) variant ON true
            WHERE p.file_id=ANY(%s::uuid[])""", (ids,)).fetchall()
        if len(found)!=len(ids):
            raise HTTPException(404, 'Fotovorschau nicht verfügbar.')
        result, rows = {}, {}
        for item in found:
            if item['role']!='lumen_app' or item['actor']!=str(user['id']):
                raise HTTPException(403, 'Die Dateitransaktion gehört nicht zu diesem Benutzer.')
            identity=item['id']
            original, variant = item['original'], item['variant']
            original_tasks=tuple(sorted(item['original_tasks'],key=str))
            variant_tasks=tuple(sorted(item['variant_tasks'],key=str))
            if len(original_tasks)>1 or len(variant_tasks)>1:
                raise HTTPException(404, 'Fotovorschau nicht verfügbar.')
            # Linked task artifacts retain the canonical result reader and its current lease.
            if original_tasks:original=_read_file(db,identity,user,expected=original_tasks)[0]
            if variant_tasks:variant=_read_file(db,variant['id'],user,expected=variant_tasks)[0]
            if (original['purpose']!='user' or not original['current'] or original['trashed']
                    or original['mime'] not in MIMES or not item['allowed']
                    or variant['purpose']!='photo_preview' or str(variant['saved_from'])!=str(identity)):
                raise HTTPException(404, 'Fotovorschau nicht verfügbar.')
            result[identity]=(tuple(original[k] for k in FIELDS),tuple(variant[k] for k in FIELDS),
                              original_tasks,variant_tasks)
            rows[identity]=variant
        return result, rows


def read(row, store):
    if row['size']>MAX_BYTES or row['mime'] not in ('image/jpeg','image/png','image/webp','image/gif'):
        raise HTTPException(413, 'Diese Vorschau benötigt einen einzelnen Abruf.')
    with store.open(row['storage_key'] or str(row['id']), max_bytes=MAX_BYTES) as stream:
        data=stream.read(MAX_BYTES+1)
    if len(data)!=row['size'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
        raise HTTPException(409, 'Die Vorschau wurde während des Lesens geändert.')
    return data


class _Batch:
    def __init__(self):
        self.pending={}
        self.closed=False
        self.lock=Lock()

    def close(self):
        with self.lock:
            if self.closed:return
            self.closed=True
            for future in tuple(self.pending):future.cancel()
            self.pending.clear()
            _slots.release()


def response(ids, request, user):
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, 'Fotovorschauen werden geladen. Bitte kurz warten.')
    batch=_Batch()
    try:
        before,rows=snapshot(ids,user)
        stores={key:Objects(target(key)) for key in {row['storage_target'] for row in rows.values()}}
        for key,store in stores.items():
            store.prefetch_headers([row['storage_key'] or str(row['id']) for row in rows.values() if row['storage_target']==key])
        batch.pending={_pool.submit(read,row,stores[row['storage_target']]):identity for identity,row in rows.items()}
    except BaseException:
        batch.close()
        raise

    boundary='lumen-'+secrets.token_hex(24)
    def part(name, mime, filename=None):
        disposition=f'Content-Disposition: form-data; name="{name}"'
        if filename:disposition+=f'; filename="{filename}"'
        return (f'--{boundary}\r\n{disposition}\r\nContent-Type: {mime}\r\n\r\n').encode()

    def chunks():
        errors={}
        try:
            for future in as_completed(tuple(batch.pending)):
                identity=batch.pending.pop(future,None)
                if batch.closed or identity is None:return
                try:data=future.result()
                except Exception as error:
                    errors[str(identity)]=error.status_code if isinstance(error,HTTPException) else 503
                    continue
                started=False
                try:
                    for offset in range(0,max(1,len(data)),CHUNK_BYTES):
                        actor=current_user(request)
                        now,_=snapshot([identity],actor)
                        if now[identity]!=before[identity]:
                            raise HTTPException(409, 'Die Fotofreigabe wurde während des Lesens geändert.')
                        header=part(str(identity),rows[identity]['mime'],'thumbnail') if not started else b''
                        started=True
                        yield header+data[offset:offset+CHUNK_BYTES]
                except Exception as error:
                    errors['*']=error.status_code if isinstance(error,HTTPException) else 503
                    if started:yield b'\r\n'
                    break
                yield b'\r\n'
            if errors:
                yield part('__errors','application/json')+json.dumps(errors).encode()+b'\r\n'
            yield f'--{boundary}--\r\n'.encode()
        finally:batch.close()

    return _Response(chunks(),source=batch,lifetime=45,media_type='multipart/form-data; boundary='+boundary,
                     headers={'Cache-Control':'private, no-store','Vary':'Cookie'})
