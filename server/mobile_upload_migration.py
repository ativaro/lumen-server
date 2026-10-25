"""Explicit Mobile recovery uses the existing request resource, never an old owner selector."""
from contextlib import contextmanager
import hashlib
import re
from uuid import UUID,uuid5
from fastapi import Depends,HTTPException
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel,ConfigDict,Field
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb
from . import drive_uploads,files
from .auth import current_user
from .db import connection
from .drive_binding_migration import digest,resume_proof

class Expected(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=200)
    size:int=Field(ge=0)
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    mime:str=Field(min_length=1,max_length=200)


class Approval(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected:Expected
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')


def authority(db,user,revision=None,receipt=None):
    if user.get('device_kind')!='mobile':raise HTTPException(403,'Nur für die aktuelle Mobile-Verbindung.')
    try:
        return db.execute('SELECT lumen_lock_mobile_upload(%s,%s,%s,%s,%s) revision',
                          (user['device_id'],user['csrf'],revision,None if receipt is None else receipt['id'],
                           None if receipt is None else Jsonb(receipt['result']))).fetchone()['revision']
    except InsufficientPrivilege:
        raise HTTPException(403,'Die Mobile-Sitzung oder Gerätefreigabe hat sich geändert.') from None


@contextmanager
def current_request(db,user):
    revision=authority(db,user)
    yield revision
    authority(db,user,revision)


def completed_upload(db,row):
    saved=db.execute('SELECT * FROM files WHERE id=%s FOR SHARE',(row['id'],)).fetchone()
    if saved is None:
        if row['completed']:raise HTTPException(409,'Die ursprüngliche abgeschlossene Datei ist nicht verfügbar. Keine neue Datei erstellt.')
        return None
    meta=row['metadata']
    mime=files.staged_upload_mime(db,row['data_owner'],UUID(meta['folder']) if meta.get('folder') else None,meta['name'],meta['mime'])
    if (saved['author_id']!=row['user_id'] or saved['data_owner']!=row['data_owner']
        or saved['purpose']!='user' or not saved['current'] or saved['trashed']
        or saved['name']!=files.upload_name(meta['name'])
        or any(saved[key]!=meta[key] for key in ('size','sha256')) or saved['mime']!=mime
        or str(saved['folder_id'])!=str(meta.get('folder'))
        or not re.fullmatch('[a-f0-9]{64}',saved['upload_fingerprint'] or '')):
        raise HTTPException(409,'Die ursprüngliche Datei wurde verändert. Keine neue Datei erstellt.')
    from .storage import Objects,target
    checksum=hashlib.sha256();size=0
    with Objects(target(saved['storage_target'])).open(saved['storage_key'] or str(saved['id'])) as stored:
        while chunk:=stored.read(256*1024):
            size+=len(chunk)
            if size>row['size']:raise HTTPException(409,'Die ursprünglichen Dateibytes wurden verändert.')
            checksum.update(chunk)
    if size!=row['size'] or checksum.hexdigest()!=meta['sha256']:
        raise HTTPException(409,'Die ursprünglichen Dateibytes wurden verändert.')
    return saved


def resource(db,row,user,*,completed_snapshot=None,review=False):
    meta=row['metadata']
    folder=UUID(meta['folder']) if meta.get('folder') else None
    files.mobile_folder_access(db,user,row['data_owner'],folder)
    if db.execute('SELECT lumen_data_role(%s) role',(row['data_owner'],)).fetchone()['role'] in ('manager','editor'):
        db.execute('SELECT lumen_lock_data_owner(%s,true)',(row['data_owner'],))
    saved=completed_upload(db,row)
    verified=saved if review or (saved is not None and digest(saved)==completed_snapshot) else None
    files.staged_upload_access(db,row,user,verified_receipt=verified)
    return saved


def proof(db,row,user,revision):
    return digest([resume_proof(db,row),str(user['device_id']),revision,hashlib.sha256(user['csrf'].encode()).hexdigest()])


def authorize_resume(db,row,user,fingerprint=None):
    revision=authority(db,user)
    fingerprint=fingerprint or user.get('upload_approval')
    if not re.fullmatch('[a-f0-9]{64}',fingerprint or ''):
        raise HTTPException(409,'Die konkrete Bestätigung dieser Übertragung fehlt. Erneut prüfen.')
    approved=db.execute('''SELECT id,result FROM drive_binding_receipts
        WHERE user_id=%s AND device_id=%s AND fingerprint=%s AND result->'mobile_resume'->>'id'=%s
        AND result->'mobile_resume'->>'proof'=%s''',
        (user['id'],user['device_id'],fingerprint,str(row['id']),proof(db,row,user,revision))).fetchone()
    if not approved:raise HTTPException(409,'Diese ältere Mobile-Übertragung zuerst prüfen und ausdrücklich bestätigen.')
    authority(db,user,revision,approved)
    expected=approved['result']['mobile_resume'].get('completed_file')
    saved=resource(db,row,user,completed_snapshot=expected)
    if expected is not None and (saved is None or digest(saved)!=expected):
        raise HTTPException(409,'Das bestätigte ursprüngliche Datei-Receipt wurde verändert.')
    authority(db,user,revision,approved)


@contextmanager
def original(request_id,user):
    with connection() as admin:
        if not admin.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) ok',
                      (f'drive-request:{drive_uploads.principal(user)}:{request_id}',)).fetchone()['ok']:
            raise HTTPException(409,'Diese Übertragung wird gerade verarbeitet.')
        rows=admin.execute('''SELECT * FROM drive_uploads WHERE user_id=%s AND device_id=%s
            AND metadata->>'request_id'=%s LIMIT 2''',(user['id'],drive_uploads.principal(user),str(request_id))).fetchall()
        if len(rows)!=1:raise HTTPException(409,'Kein eindeutiger ursprünglicher Serverauftrag. Der lokale Auftrag bleibt erhalten.')
        row=rows[0]
        if not admin.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) ok',(str(row['id']),)).fetchone()['ok']:
            raise HTTPException(409,'Diese Übertragung wird gerade verarbeitet.')
        yield row


def inspect(db,row,expected,user,revision):
    if any(row['metadata'].get(k)!=v for k,v in expected.model_dump().items()):
        raise HTTPException(409,'Die lokale Datei stimmt nicht mit dem ursprünglichen Serverauftrag überein.')
    saved=resource(db,row,user,review=True)
    if saved is not None and row['received']!=row['size']:
        raise HTTPException(409,'Die ursprüngliche Veröffentlichung ist nicht eindeutig.')
    folder=None
    if row['metadata'].get('folder'):
        folder=db.execute('SELECT name FROM file_folders WHERE id=%s',(UUID(row['metadata']['folder']),)).fetchone()
    project=None
    if row['data_owner'].project_id:
        project=db.execute('SELECT title FROM project_collections WHERE id=%s',(row['data_owner'].project_id,)).fetchone()
    destination=project['title'] if project else 'Meine Dateien'
    if folder:destination+=' / '+folder['name']
    view=dict(request_id=row['metadata']['request_id'],upload=drive_uploads.result(row),
              original_metadata=row['metadata'],destination=destination,
              file=None if saved is None else {k:str(saved[k]) if isinstance(saved[k],UUID) else saved[k] for k in ('id','folder_id','name','size')})
    view['fingerprint']=digest([view,proof(db,row,user,revision),None if saved is None else digest(saved)])
    return view,saved


def review(request_id:UUID,body:Expected,user=Depends(current_user)):
    with connection(user['id']) as db,current_request(db,user) as revision,original(request_id,user) as row:
        view,_=inspect(db,row,body,user,revision)
        return JSONResponse(jsonable_encoder(view),headers={'Cache-Control':'no-store'})


def adopt(request_id:UUID,body:Approval,user=Depends(current_user)):
    with connection(user['id']) as db,current_request(db,user) as revision,original(request_id,user) as row:
        view,saved=inspect(db,row,body.expected,user,revision)
        if view['fingerprint']!=body.fingerprint:raise HTTPException(409,'Die Vorschau hat sich geändert. Erneut prüfen.')
        result=dict(mobile_resume=dict(id=str(row['id']),proof=proof(db,row,user,revision),
                    completed_file=None if saved is None else digest(saved)))
        db.execute('''INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING''',
            (uuid5(row['id'],body.fingerprint),user['id'],user['device_id'],body.fingerprint,
             Jsonb({'mobile_request_id':str(request_id),'expected':body.expected.model_dump()}),Jsonb(result)))
        authorize_resume(db,row,user,body.fingerprint)
        return JSONResponse(jsonable_encoder(view),headers={'Cache-Control':'no-store'})
