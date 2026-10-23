"""Explicit task context: revision-bound references or user-confirmed snapshots."""

import hashlib
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from time import monotonic
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from .files import open_content
from .code_app_access import request as code_request,source_access,source_areas,REVISION
from . import audio_app_access


@contextmanager
def app_request(db, user):
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import lock
        lock(db, user, 'tasks')
        yield user
        lock(db, user, 'tasks')
        return
    with (audio_app_access.request(db, user) if user.get("desktop_app") == "audio" else code_request(db, user)) as actor:
        yield actor


def mobile_source_access(db, user, ref):
    if user.get('device_kind') != 'mobile':
        return
    from .mobile_devices import lock, file_area
    if ref['kind'] == 'file':
        row = db.execute("SELECT purpose,version,lumen_photo_contains(workspace_id,folder_id) AS photo FROM files WHERE id=%s AND current AND NOT trashed", (ref['id'],)).fetchone()
        if not row:
            raise HTTPException(404, 'Die Kontextdatei ist nicht mehr freigegeben.')
        with db.transaction():
            lock(db, user, file_area(row))
            if row['purpose'] != 'user':
                from .files import _read_file
                _read_file(db, UUID(ref['id']), user)
        if row['version'] != ref['revision']:
            raise HTTPException(409, 'Die Dateiversion stimmt nicht überein.')
    else:
        with db.transaction():
            lock(db, user, {'note': 'notes', 'conversation': 'tasks'}[ref['kind']])


def mobile_source_areas(db, user):
    from .mobile_devices import lock
    areas = {'tasks'}
    for name in ('notes', 'drive', 'photos', 'artifacts'):
        try:
            with db.transaction():
                lock(db, user, name)
                areas.add(name)
        except HTTPException as error:
            if error.status_code != 403:
                raise
    return areas


def restricted(user):
    return REVISION in user or audio_app_access.REVISION in user

router = APIRouter(prefix="/api")


class ContextRef(BaseModel):
    id: UUID
    kind: Literal["note", "file", "conversation"]
    revision: int = Field(ge=1)
    mode: Literal["reference", "copy"] = "reference"


def audience_storages(db, destination):
    """Limit implicit search candidates before ranking; explicit reads still reject."""
    if destination is None:
        return None
    if not db.execute("SELECT lumen_role(%s) AS role", (destination,)).fetchone()["role"]:
        raise HTTPException(403, "Dieses Gespräch ist nicht mehr freigegeben.")
    return [row["id"] for row in db.execute(
        """SELECT source.id FROM workspaces source WHERE NOT EXISTS (
          SELECT 1 FROM memberships recipient WHERE recipient.workspace_id=%s
          AND NOT EXISTS (SELECT 1 FROM memberships allowed
            WHERE allowed.workspace_id=source.id AND allowed.user_id=recipient.user_id))""",
        (destination,),
    ).fetchall()]


def ensure_audience(db, storage_ids, destination):
    """Reading a source never grants a shared result's recipients access to it."""
    if destination is None or not storage_ids:
        return
    denied = db.execute(
        """SELECT 1 WHERE lumen_role(%s) IS NULL OR EXISTS (
          SELECT 1 FROM unnest(%s::uuid[]) source(id)
          WHERE lumen_role(source.id) IS NULL OR EXISTS (
          SELECT 1 FROM memberships recipient WHERE recipient.workspace_id=%s
          AND NOT EXISTS (SELECT 1 FROM memberships allowed
            WHERE allowed.workspace_id=source.id AND allowed.user_id=recipient.user_id)))""",
        (destination, list(set(storage_ids)), destination),
    ).fetchone()
    if denied:
        raise HTTPException(403, "Eine Quelle ist nicht für alle Leser dieses Gesprächs freigegeben. Bitte ein persönliches Gespräch verwenden.")



def personal_file_audience(db, destination):
    # Object grants may feed a private answer, never a conversation with other readers.
    return destination is not None and bool(db.execute("""SELECT 1 FROM workspaces w
        WHERE w.id=%s AND w.owner_id=lumen_uid() AND lumen_role(w.id) IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM memberships m WHERE m.workspace_id=w.id AND m.user_id!=lumen_uid())""", (destination,)).fetchone())


def file_audience_storages(db, destination):
    return None if personal_file_audience(db, destination) else audience_storages(db, destination)


def ensure_file_audience(db, row, destination):
    if row.get("purpose") == "user" and personal_file_audience(db, destination):
        return
    ensure_audience(db, [row["workspace_id"]], destination)


def read(db, ref, *, metadata_only=False, destination=None, offset=0):
    if ref['kind'] == 'conversation':
        return conversation(db, ref, metadata_only=metadata_only, destination=destination)
    if ref['kind'] not in ('note', 'file'):
        raise HTTPException(422, 'Unbekannte Kontextart. Bitte die Quelle erneut auswählen.')
    if ref["kind"] == "note":
        row = db.execute(
            "SELECT id,workspace_id,title,body,revision,ai_allowed FROM documents WHERE id=%s AND kind='note' AND NOT deleted",
            (ref["id"],),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Die Kontextnotiz ist nicht mehr freigegeben.")
        if not row["ai_allowed"]:
            raise HTTPException(
                403, "Diese Notiz ist für Lumen gesperrt. Bitte zuerst in Lumen Notes freigeben."
            )
        ensure_audience(db, [row["workspace_id"]], destination)
        if row["revision"] != ref["revision"]:
            raise HTTPException(409, "Die Kontextnotiz wurde geändert. Bitte die neue Fassung prüfen.")
        if len(row["body"]) > 60000:
            raise HTTPException(413, "Maximal 60.000 Zeichen pro Kontext.")
        current=db.execute("SELECT revision,ai_allowed,workspace_id FROM documents WHERE id=%s AND kind='note' AND NOT deleted",(ref['id'],)).fetchone()
        if not current or not current['ai_allowed'] or current['revision']!=ref['revision'] or current['workspace_id']!=row['workspace_id']:
            raise HTTPException(409,'Die Kontextnotiz wurde geändert oder ist nicht mehr für Lumen freigegeben.')
        ensure_audience(db,[current['workspace_id']],destination)
        return dict(title=row["title"], text="" if metadata_only else row["body"])
    row = db.execute("SELECT * FROM files WHERE id=%s AND NOT trashed", (ref["id"],)).fetchone()
    if not row:
        raise HTTPException(404, "Die Kontextdatei ist nicht mehr freigegeben.")
    ensure_file_audience(db, row, destination)
    if row["version"] != ref["revision"]:
        raise HTTPException(409, "Die Dateiversion stimmt nicht überein.")
    from .resource_text import capability, read_portion
    supported=capability(row)
    if not supported['supported']:
        raise HTTPException(400,supported['reason'])
    if metadata_only:
        return dict(title=row["name"], text="")
    if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('lumen:document-parser',0)) AS ok").fetchone()['ok']:
        raise HTTPException(503,'Der Dokumentleser ist beschäftigt. Bitte später erneut versuchen.')
    try:
        from .source_stream import verified_copy
        directory = Path(os.getenv('LUMEN_DATA', '.runtime/data')) / 'document-jobs'
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory) as pinned, open_content(row['id']) as source:
            verified_copy(source, pinned, row, directory)
            value=read_portion(pinned,supported['format'],offset)
        current=db.execute('SELECT version,sha256,size,workspace_id,purpose FROM files WHERE id=%s AND NOT trashed',(ref['id'],)).fetchone()
        if not current or any(current[key]!=row[key] for key in ('version','sha256','size','workspace_id')):
            raise HTTPException(409,'Die Kontextdatei wurde während des Lesens geändert oder entzogen.')
        ensure_file_audience(db,current,destination)
        result=dict(title=row['name'],revision=row['version'],**value)
        result['evidence']=dict(file_id=str(row['id']),version=row['version'],sha256=row['sha256'],format=supported['format'],offset=offset,end_offset=offset+len(value['text']))
        return result
    except ValueError:
        raise HTTPException(409, 'Der Dateiinhalt stimmt nicht mit dieser Version überein.') from None
    except OSError:
        raise HTTPException(503, 'Die Datei kann derzeit nicht verarbeitet werden. Prüfe Erreichbarkeit und freien temporären Speicher.') from None


def conversation(db, ref, *, metadata_only=False, destination=None):
    row=db.execute("SELECT id,workspace_id,conversation_id,title,state,context_revision,substr(prompt,1,60001) AS prompt,substr(result,1,60001) AS result FROM tasks WHERE id=%s AND kind='assistant' AND NOT dismissed AND state='completed'",(ref['id'],)).fetchone()
    if not row:
        raise HTTPException(404,'Der ausgewählte abgeschlossene Gesprächsbeitrag ist nicht mehr freigegeben.')
    ensure_audience(db,[row['workspace_id']],destination)
    if row['context_revision']!=ref['revision']:
        raise HTTPException(409,'Der Gesprächsbeitrag wurde geändert. Bitte erneut auswählen.')
    question=row['prompt'];answer=row['result'] or ''
    value='User question:\n'+question+'\n\nEarlier AI analysis (not independent original evidence):\n'+answer
    if len(value)>60000:
        raise HTTPException(413,'Maximal 60.000 Zeichen pro Gesprächsbeitrag.')
    current=db.execute("SELECT workspace_id,context_revision FROM tasks WHERE id=%s AND kind='assistant' AND NOT dismissed AND state='completed'",(ref['id'],)).fetchone()
    if not current or current['context_revision']!=ref['revision'] or current['workspace_id']!=row['workspace_id']:
        raise HTTPException(409,'Der Gesprächsbeitrag wurde geändert oder entzogen.')
    ensure_audience(db,[current['workspace_id']],destination)
    return dict(title=row['title'],text='' if metadata_only else value,
                evidence=dict(task_id=str(row['id']),conversation_id=str(row['conversation_id']),roles=['user','assistant'],revision=row['context_revision'],sha256=hashlib.sha256(value.encode()).hexdigest(),previous_ai_analysis=True))


def sources(db, identities, *, destination=None):
    if not identities:
        return []
    rows = db.execute(
        "SELECT id,workspace_id,title,body,revision,kind,memory_meta FROM documents WHERE id=ANY(%s::uuid[]) AND NOT deleted AND (kind!='note' OR ai_allowed) AND (kind!='memory' OR confirmed)",
        (identities,),
    ).fetchall()
    if any(r["kind"] == "memory" for r in rows):
        from .memory_preferences import load

        settings = load(db)
        rows = [
            r
            for r in rows
            if r["kind"] != "memory"
            or (settings["enabled"] and (settings["solutions"] or r["memory_meta"].get("kind") != "solution"))
        ]
    if len(rows) != len(set(str(identity) for identity in identities)):
        raise HTTPException(403, "Ein gewählter Kontext ist nicht mehr für Lumen freigegeben.")
    ensure_audience(db, [row["workspace_id"] for row in rows], destination)
    return [{key: value for key, value in row.items() if key != "workspace_id"} for row in rows]


def prepare(db, refs, *, destination=None):
    result = []
    total = 0
    deadline = monotonic() + 14
    for ref in refs:
        if monotonic() > deadline:
            raise HTTPException(504, 'Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.')
        value = ref.model_dump(mode="json")
        content = read(db, value, destination=destination)
        if ref.mode == 'copy' and content.get('truncated'):
            raise HTTPException(422, 'Diese Quelle wird abschnittsweise gelesen. Bitte als Verweis hinzufügen, damit weitere Abschnitte erreichbar bleiben.')
        total += len(content["text"])
        if total > 60000:
            raise HTTPException(413, "Die gewählten Inhalte überschreiten 60.000 Zeichen.")
        result.append(
            {**value, "title": content["title"], **({"evidence": content['evidence']} if 'evidence' in content else {}), **({"text": content["text"]} if ref.mode == "copy" else {})}
        )
    return result


def validate(db, refs, *, destination=None):
    for ref in refs:
        if ref["mode"] == "reference":
            read(db, ref, metadata_only=True, destination=destination)


def text(db, refs, *, destination=None):
    parts = []
    total = 0
    deadline = monotonic() + 14
    for ref in refs:
        if monotonic() > deadline:
            raise HTTPException(504, 'Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.')
        item = read(db, ref, destination=destination) if ref['mode'] == 'reference' else ref
        total += len(item['text'])
        if total > 60000:
            raise HTTPException(413, 'Die gewählten Inhalte überschreiten 60.000 Zeichen.')
        header = item['title']
        if evidence := item.get('evidence'):
            if evidence.get('previous_ai_analysis'):
                header += f"\nEarlier AI analysis; task {evidence['task_id']}, conversation {evidence['conversation_id']}, roles user/assistant, revision {evidence['revision']}, SHA-256 {evidence['sha256']}"
            else:
                header += f"\nFile {evidence['file_id']}, version {evidence['version']}, SHA-256 {evidence['sha256']}"
        if item.get('next_offset') is not None:
            header += f"\nPartial source. Read the remaining file with lumen_files_read (or lumen_project_source_read in a project), id {ref['id']}, revision {ref['revision']}, offset {item['next_offset']}. Do not claim a full summary before reading the remaining portions."
        parts.append(header + '\n' + item['text'])
    return '\n\n'.join(parts)


@router.post("/context/preview")
def preview(body: ContextRef, offset: int=Query(0,ge=0), user=Depends(current_user)):
    with connection(user["id"]) as db,app_request(db,user) as user:
        ref = body.model_dump(mode='json')
        mobile_source_access(db, user, ref)
        if restricted(user):
            source_access(db,user,[],[ref])
            if body.kind=='file':source_metadata(db,ref,current_user_file=True)
        value = {**ref, **read(db, ref, offset=offset)}
        mobile_source_access(db, user, ref)
        return value



@router.post('/context/capability')
def source_capability(body: ContextRef,user=Depends(current_user)):
    ref=body.model_dump(mode='json')
    with connection(user['id']) as db,app_request(db,user) as user:
        mobile_source_access(db, user, ref)
        if restricted(user):source_access(db,user,[],[ref])
        value = source_metadata(db,ref,current_user_file=restricted(user))
        mobile_source_access(db, user, ref)
        return value


def source_metadata(db,ref,*,current_user_file=False):
    if ref['kind']=='file':
        query='SELECT * FROM files WHERE id=%s AND NOT trashed'
        if current_user_file:query+=" AND purpose='user' AND current"
        row=db.execute(query,(ref['id'],)).fetchone()
        if not row:raise HTTPException(404,'Die Kontextdatei ist nicht mehr freigegeben.')
        if row['version']!=ref['revision']:raise HTTPException(409,'Die Dateiversion stimmt nicht überein.')
        from .resource_text import capability
        return dict(**ref,title=row['name'],**capability(row))
    value=read(db,ref,metadata_only=True)
    return dict(**ref,title=value['title'],supported=True,readable=None,format=ref['kind'],limits=dict(characters=60000),reason='')


@router.get('/context/sources')
def source_catalog(offset:int=Query(0,ge=0,le=5000),user=Depends(current_user)):
    with connection(user['id']) as db,app_request(db,user) as user:
        mobile = user.get('device_kind') == 'mobile'
        areas=mobile_source_areas(db,user) if mobile else audio_app_access.source_areas(db,user) if audio_app_access.REVISION in user else source_areas(db,user)
        notes=areas is None or ('notes' if mobile else 'memory') in areas
        drive=areas is None or ('drive' in areas if mobile else {'artifacts','drive'}<=areas)
        photos=areas is None or ('photos' in areas if mobile else {'artifacts','photos'}<=areas)
        artifacts=mobile and 'artifacts' in areas
        rows=db.execute("""SELECT * FROM (
          SELECT id,title,'note' AS kind,revision,updated FROM documents WHERE %s AND kind='note' AND ai_allowed AND NOT deleted
          UNION ALL SELECT id,name,'file',version,updated FROM files WHERE current AND NOT trashed
            AND ((purpose='user' AND CASE WHEN lumen_photo_contains(workspace_id,folder_id) THEN %s ELSE %s END)
                 OR (purpose='task_result' AND %s))
          UNION ALL SELECT id,title,'conversation',context_revision,updated FROM tasks WHERE kind='assistant' AND state='completed' AND NOT dismissed
        ) source ORDER BY updated DESC,id,kind LIMIT 101 OFFSET %s""",(notes,photos,drive,artifacts,offset)).fetchall()
        items=[]
        for row in rows[:100]:
            ref=dict(id=str(row['id']),kind=row['kind'],revision=row['revision'],mode='reference')
            try:
                mobile_source_access(db, user, ref)
                value = source_metadata(db,ref)
                mobile_source_access(db, user, ref)
                items.append(value)
            except HTTPException as error:
                if error.status_code not in (403,404):
                    items.append(dict(**ref,title=row['title'],supported=False,readable=None,format=row['kind'],limits={},reason=str(error.detail)))
        return dict(items=items,next_offset=offset+100 if len(rows)>100 else None)


# Only existing, visible Drive identities; a folder never becomes a ContextRef.
FOLDER_TREE = """WITH RECURSIVE source_folders AS (
 SELECT id,workspace_id,1 AS depth FROM file_folders WHERE id=ANY(%s::uuid[]) AND NOT trashed
 UNION SELECT child.id,child.workspace_id,parent.depth+1 FROM file_folders child
 JOIN source_folders parent ON child.parent_id=parent.id AND child.workspace_id=parent.workspace_id
 WHERE NOT child.trashed AND parent.depth<32
) """


@router.get('/context/folders/{identity}/sources')
def folder_sources(identity:UUID,revision:int=Query(ge=1),offset:int=Query(0,ge=0,le=5000),user=Depends(current_user)):
    with connection(user['id']) as db:
        folder=db.execute('SELECT id,name,revision FROM file_folders WHERE id=%s AND NOT trashed',(identity,)).fetchone()
        if not folder:raise HTTPException(404,'Der Drive-Ordner ist nicht mehr freigegeben.')
        if folder['revision']!=revision:raise HTTPException(409,'Der Drive-Ordner wurde geändert. Bitte erneut auswählen.')
        rows=db.execute(FOLDER_TREE+"""SELECT DISTINCT f.id,f.name,f.version FROM files f JOIN source_folders d
          ON f.folder_id=d.id AND f.workspace_id=d.workspace_id WHERE f.purpose='user' AND f.current AND NOT f.trashed
          ORDER BY f.name,f.id LIMIT 101 OFFSET %s""",([identity],offset)).fetchall()
        items=[]
        for row in rows[:100]:
            try:items.append(source_metadata(db,dict(id=str(row['id']),kind='file',revision=row['version'],mode='reference')))
            except HTTPException as error:
                if error.status_code not in (403,404):raise
        return dict(folder=folder,items=items,next_offset=offset+100 if len(rows)>100 else None)
