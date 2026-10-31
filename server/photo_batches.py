"""Bounded thumbnail batches with fresh authority before every emitted chunk."""
import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import BoundedSemaphore, Lock

from fastapi import HTTPException

from .auth import current_user
from .db import connection
from .files import _read_files
from .file_ranges import _Response
from .photo_formats import MIMES
from .storage import Objects, target

_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='photo-read')
_slots = BoundedSemaphore(4)
MAX_BYTES = 2 * 1024 * 1024
CHUNK_BYTES = 95 * 1024  # Base64 plus framing stays below the existing 128 KiB recheck boundary.
FIELDS = ('id','family','version','revision','purpose','author_id','data_owner','mime',
          'current','trashed','size','sha256','storage_target','storage_key','saved_from')


def snapshot(ids, user):
    with connection(user['id']) as db:
        links = {row['file_id']:row['thumbnail_id'] for row in db.execute(
            'SELECT file_id,thumbnail_id FROM photos WHERE file_id=ANY(%s::uuid[])', (ids,)).fetchall()}
        if len(links)!=len(ids) or not all(links.values()):
            raise HTTPException(404, 'Fotovorschau nicht verfügbar.')
        keys = list(dict.fromkeys([*ids,*links.values()]))
        rows, bindings = _read_files(db, keys, user)
        allowed = {row['id']:row['allowed'] for row in db.execute(
            'SELECT id,lumen_photo_contains(data_owner,folder_id) AS allowed FROM files WHERE id=ANY(%s::uuid[])', (ids,)).fetchall()}
        result = {}
        for identity in ids:
            original, variant = rows[identity], rows[links[identity]]
            if (original['purpose']!='user' or not original['current'] or original['trashed']
                    or original['mime'] not in MIMES or not allowed.get(identity)
                    or variant['purpose']!='photo_preview' or variant['saved_from']!=identity):
                raise HTTPException(404, 'Fotovorschau nicht verfügbar.')
            result[identity] = (tuple(original[k] for k in FIELDS),
                                tuple(variant[k] for k in FIELDS), bindings[identity], bindings[variant['id']])
        return result, {identity:rows[links[identity]] for identity in ids}


def read(row, destination):
    if row['size']>MAX_BYTES or row['mime'] not in ('image/jpeg','image/png','image/webp','image/gif'):
        raise HTTPException(413, 'Diese Vorschau benötigt einen einzelnen Abruf.')
    with Objects(destination).open(row['storage_key'] or str(row['id'])) as stream:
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
            for future in self.pending:future.cancel()
            self.pending.clear()
            _slots.release()


def response(ids, request, user):
    if not _slots.acquire(blocking=False):
        raise HTTPException(429, 'Fotovorschauen werden geladen. Bitte kurz warten.')
    batch=_Batch()
    try:
        before,rows=snapshot(ids,user)
        destinations={key:target(key) for key in {row['storage_target'] for row in rows.values()}}
        batch.pending={_pool.submit(read,row,destinations[row['storage_target']]):identity for identity,row in rows.items()}
    except BaseException:
        batch.close()
        raise

    def chunks():
        try:
            for future in as_completed(tuple(batch.pending)):
                identity=batch.pending.pop(future,None)
                if batch.closed or identity is None:return
                try:
                    data=future.result()
                    for start in range(0,max(1,len(data)),CHUNK_BYTES):
                        actor=current_user(request)
                        now,_=snapshot([identity],actor)
                        if now[identity]!=before[identity]:
                            raise HTTPException(409, 'Die Fotofreigabe wurde während des Lesens geändert.')
                        part=data[start:start+CHUNK_BYTES]
                        yield json.dumps({'id':str(identity),'mime':rows[identity]['mime'],
                                          'data':base64.b64encode(part).decode(),
                                          'done':start+len(part)>=len(data)},separators=(',',':')).encode()+b'\n'
                except Exception as error:
                    status=error.status_code if isinstance(error,HTTPException) else 503
                    yield json.dumps({'id':str(identity),'status':status}).encode()+b'\n'
                    if status in (401,403):return
        finally:batch.close()

    return _Response(chunks(),source=batch,lifetime=45,media_type='application/x-ndjson',
                     headers={'Cache-Control':'private, no-store','Vary':'Cookie'})
