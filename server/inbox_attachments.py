"""Private draft files use the existing encrypted app_data object store."""

import hashlib
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from starlette.concurrency import run_in_threadpool
import tempfile
import os
from fastapi.responses import StreamingResponse
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from .auth import current_user
from .db import connection
from .inbox import task_lock, owned
from .inbox_drafts import record, public
from .files import upload_name
from . import storage

router = APIRouter(prefix="/api/inbox")


def manifest(db, draft):
    rows = db.execute(
        "SELECT * FROM inbox_draft_attachments WHERE draft_id=%s AND ready AND NOT removed ORDER BY created,id",
        (draft["id"],),
    ).fetchall()
    return [{key: row[key] for key in ("id", "name", "size")} for row in rows]


def selected(db, draft):
    ids = [UUID(item["id"]) for item in draft["details"].get("attachments", [])]
    if not ids:
        return []
    rows = db.execute(
        "SELECT * FROM inbox_draft_attachments WHERE draft_id=%s AND id=ANY(%s) AND ready AND NOT removed FOR SHARE",
        (draft["id"], ids),
    ).fetchall()
    if len(rows) != len(ids):
        raise HTTPException(409, "Ein geprüfter Anhang ist nicht mehr verfügbar. Entwurf neu laden.")
    from .mail_document import image_ids
    referenced=image_ids(draft['details'].get('body_html'))
    if referenced-set(str(row['id']) for row in rows):
        raise HTTPException(409,"Ein Bild im Text ist nicht mehr angehängt.")
    for row in rows:
        calendar=draft['details'].get('calendar',{})
        if str(row['id'])==calendar.get('attachment'):
            row['content_type']='text/calendar; charset=utf-8; method='+calendar['method']
        row['inline_type']=draft['details'].get('image_types',{}).get(str(row['id'])) if str(row['id']) in referenced else None
        if str(row['id']) in referenced and not row['inline_type']:
            raise HTTPException(409,"Bildanhang konnte nicht geprüft werden.")
    return sorted(rows, key=lambda row: ids.index(row["id"]))


@router.post("/drafts/{identity}/attachments/{attachment_id}")
async def upload(
    identity: UUID,
    attachment_id: UUID,
    request: Request,
    revision: int = Query(ge=1),
    name: str = Query(min_length=1, max_length=1024),
    size: int = Query(ge=0, le=2**63 - 1),
    inline: bool = False,
    user=Depends(current_user),
):
    if inline and size>10*1024**2:
        raise HTTPException(413,"Bilder im Text dürfen höchstens 10 MiB groß sein.")
    await run_in_threadpool(check_upload, identity, attachment_id, name, revision, size, user)
    with storage.upload_slot(), tempfile.TemporaryFile() as output:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > size:
                raise HTTPException(413, "Die Übertragung ist größer als angekündigt.")
            stats = os.statvfs(tempfile.gettempdir())
            if stats.f_bavail * stats.f_frsize - len(chunk) < 136 * 1024**2:
                raise HTTPException(
                    507, "Temporäre Speicherreserve erreicht. Die Übertragung wurde angehalten."
                )
            await run_in_threadpool(output.write, chunk)
        if received != size:
            raise HTTPException(400, "Die Übertragung ist unvollständig.")
        output.seek(0)
        return await run_in_threadpool(save_upload, identity, attachment_id, name, output, revision, user, inline=inline)


def check_upload(identity, attachment_id, name, revision, size, user, *, directory=None):
    with connection(user["id"]) as db:
        task_lock(db, user)
        draft = record(db, identity)
        owned(db, draft["account_id"], user)
        previous = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s AND draft_id=%s AND ready AND NOT removed",
            (attachment_id, identity),
        ).fetchone()
        try:
            filename = upload_name(name)
        except ValueError:
            raise HTTPException(422, "Ungültiger Dateiname.") from None
        replay = previous and previous["name"] == filename and previous["size"] == size
        if draft["state"] != "pending" or (draft["revision"] != revision and not replay):
            raise HTTPException(409, "Entwurf inzwischen geändert. Bitte neu laden.")
    with storage.storage_errors():
        destination = storage.dedicated(storage.target(category="app_data"))
        status = storage.capacity(destination)
        from .storage_crypto import encoded_size

        needed = encoded_size(size)
        if not replay and (
            status["used"] + needed > destination["budget_bytes"]
            or (status["free"] is not None and status["free"] - needed < status["reserve"])
        ):
            raise HTTPException(
                507, "Das Speicherbudget oder die Speicherreserve reicht für diesen Anhang nicht aus."
            )
    stats = os.statvfs(directory or tempfile.gettempdir())
    if stats.f_bavail * stats.f_frsize - size < 136 * 1024**2:
        raise HTTPException(
            507,
            "Nicht genügend temporärer Speicher für diesen Anhang. Als Drive-Link teilen oder Speicher freigeben.",
        )


def save_upload(identity, attachment_id, filename, stream, revision, user, *, source=None, inline=False):
    from psycopg.types.json import Jsonb

    with connection(user["id"]) as db:
        task_lock(db, user)
        draft = record(db, identity)
        owned(db, draft["account_id"], user)
        if draft["state"] != "pending":
            raise HTTPException(409, "Anhänge nur in einem offenen Entwurf ändern.")
    name = upload_name(filename)
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    head=stream.read(16)
    image_type=('image/png' if head.startswith(b'\x89PNG\r\n\x1a\n') else 'image/jpeg' if head.startswith(b'\xff\xd8\xff') else 'image/gif' if head.startswith((b'GIF87a',b'GIF89a')) else 'image/webp' if head.startswith(b'RIFF') and head[8:12]==b'WEBP' else None) if size<=10*1024**2 else None
    stream.seek(0)
    if image_type:
        from PIL import Image
        try:
            with Image.open(stream) as picture:
                if picture.width*picture.height>40000000:
                    raise ValueError('Image dimensions exceed preview budget')
                picture.verify()
        except (ValueError,OSError,Image.DecompressionBombError):
            image_type=None
        finally:
            stream.seek(0)
    if inline and not image_type:
        raise HTTPException(422,"Als Bild im Text sind PNG, JPEG, GIF und WebP möglich.")
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    with connection(user["id"]) as db:
        task_lock(db, user)
        draft = record(db, identity)
        owned(db, draft["account_id"], user)
        previous = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s", (attachment_id,)
        ).fetchone()
        if previous:
            if (
                previous["draft_id"] != identity
                or previous["name"] != name
                or previous["size"] != size
                or previous["sha256"] != digest
                or previous["removed"]
            ):
                raise HTTPException(409, "Diese Anhangkennung wurde bereits anders verwendet.")
            if previous["ready"]:
                if bool(draft['details'].get('inline_images',{}).get(str(attachment_id)))!=inline:
                    raise HTTPException(409,"Dieser Anhang wurde bereits anders verwendet.")
                return public(draft)
        if draft["revision"] != revision or draft["state"] != "pending":
            raise HTTPException(409, "Entwurf inzwischen geändert. Bitte neu laden.")
        if len(draft["details"].get("attachments", [])) >= 1000:
            raise HTTPException(422, "Für mehr als 1000 Anhänge mehrere Nachrichten verwenden.")
        if not previous:
            with storage.storage_errors():
                destination = storage.dedicated(storage.target(category="app_data"))
            previous = db.execute(
                """INSERT INTO inbox_draft_attachments(id,owner_id,draft_id,name,size,sha256,target_id,object_key)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (
                    attachment_id,
                    user["id"],
                    identity,
                    name,
                    size,
                    digest,
                    destination["id"],
                    "inbox-attachment-" + attachment_id.hex,
                ),
            ).fetchone()
            if not previous:
                raise HTTPException(409, "Diese Anhangkennung wurde bereits verwendet.")
        storage._register_publication(db, previous["target_id"], previous["object_key"])
    with connection(user["id"]) as db:
        task_lock(db, user)
        draft = record(db, identity)
        owned(db, draft["account_id"], user)
        previous = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s FOR UPDATE", (attachment_id,)
        ).fetchone()
        if previous["ready"]:
            return public(draft)
        if draft["revision"] != revision or draft["state"] != "pending":
            raise HTTPException(409, "Entwurf inzwischen geändert. Bitte neu laden.")
        with storage._publication_lock(db, previous["target_id"], previous["object_key"]):
            with storage.storage_errors():
                destination = storage.dedicated(storage.target(previous["target_id"]))
                storage.Objects(destination).put(previous["object_key"], stream, encrypt=True)
            db.execute("UPDATE inbox_draft_attachments SET ready=true WHERE id=%s", (attachment_id,))
            details = dict(
                draft["details"], attachments=[dict(item, id=str(item["id"])) for item in manifest(db, draft)]
            )
            if image_type:
                details['image_types']={**details.get('image_types',{}),str(attachment_id):image_type}
            if inline:
                details['inline_images']={**details.get('inline_images',{}),str(attachment_id):True}
            if source:
                details["attachment_sources"] = {**details.get("attachment_sources", {}), str(attachment_id): source}
            draft = db.execute(
                """UPDATE mail_drafts SET details=%s,revision=revision+1,approved_revision=NULL,
                 expires=now()+interval '24 hours' WHERE id=%s RETURNING *""",
                (Jsonb(details), identity),
            ).fetchone()
            db.execute("RESET ROLE")
            db.execute(
                "DELETE FROM storage_gc WHERE target_id=%s AND key=%s",
                (previous["target_id"], previous["object_key"]),
            )
            return public(draft)


@router.delete("/drafts/{identity}/attachments/{attachment_id}")
def remove(identity: UUID, attachment_id: UUID, revision: int, user=Depends(current_user)):
    from psycopg.types.json import Jsonb

    with connection(user["id"]) as db:
        task_lock(db, user)
        draft = record(db, identity)
        if draft["revision"] != revision or draft["state"] != "pending":
            raise HTTPException(409, "Entwurf inzwischen geändert oder bereits freigegeben.")
        row = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s AND draft_id=%s AND NOT removed FOR UPDATE",
            (attachment_id, identity),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Anhang nicht gefunden.")
        from .mail_document import image_ids
        if str(attachment_id) in image_ids(draft['details'].get('body_html')):
            raise HTTPException(409,"Das Bild zuerst aus dem Nachrichtentext entfernen.")
        db.execute("UPDATE inbox_draft_attachments SET removed=true WHERE id=%s", (attachment_id,))
        details = dict(
            draft["details"], attachments=[dict(item, id=str(item["id"])) for item in manifest(db, draft)]
        )
        draft = db.execute(
            "UPDATE mail_drafts SET details=%s,revision=revision+1,approved_revision=NULL WHERE id=%s RETURNING *",
            (Jsonb(details), identity),
        ).fetchone()
        storage._register_publication(db, row["target_id"], row["object_key"])
        return public(draft)


@router.get("/drafts/{identity}/attachments/{attachment_id}")
def download(identity: UUID, attachment_id: UUID, preview: bool=False, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute(
            "SELECT * FROM inbox_draft_attachments WHERE id=%s AND draft_id=%s AND ready AND NOT removed",
            (attachment_id, identity),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Anhang nicht gefunden.")
        draft=record(db,identity)
        image_type=draft['details'].get('image_types',{}).get(str(attachment_id))
        if preview and not image_type:
            raise HTTPException(415,"Für diesen Anhang ist keine Bildvorschau verfügbar.")

    def content():
        with (
            storage.storage_errors(),
            storage.Objects(storage.target(row["target_id"])).open(row["object_key"]) as stream,
        ):
            while chunk := stream.read(256 * 1024):
                with connection(user["id"]) as db:
                    task_lock(db, user)
                yield chunk

    return StreamingResponse(
        content(),
        media_type=image_type if preview else "application/octet-stream",
        headers={
            "Content-Disposition": ("inline" if preview else "attachment")+"; filename*=UTF-8''" + quote(row["name"], safe=""),
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/drive")
def browse_drive(after: UUID | None = None, folder: UUID | None = None,
                 query: str = Query(default="", max_length=200), user=Depends(current_user)):
    from .inbox_handoffs import grant
    from .drive_sync import inventory
    with connection(user['id']) as db:
        grant(db, user, 'drive')
        return inventory(user, after, browse=True, folder=folder, search=query)


class DriveAttachment(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: UUID
    revision: int = Field(ge=1)
    file_revision: int = Field(ge=1)


@router.post("/drafts/{identity}/drive-attachments/{file_id}")
def from_drive(identity: UUID, file_id: UUID, body: DriveAttachment, user=Depends(current_user)):
    from .files import _consumer_file, mobile_folder_access, open_content
    from .inbox_handoffs import grant
    from .source_stream import verified_copy, processing_slot
    from .compose_pdf_jobs import scratch
    attachment_id = uuid5(identity, str(body.operation_id) + ':' + str(file_id) + ':' + str(body.file_revision))
    with connection(user['id']) as db:
        grant(db, user, 'drive')
        draft = record(db, identity)
        owned(db, draft['account_id'], user)
        previous = db.execute('SELECT 1 FROM inbox_draft_attachments WHERE id=%s AND draft_id=%s AND ready AND NOT removed',
                              (attachment_id, identity)).fetchone()
        if previous:
            return public(draft)
        if draft['state'] != 'pending' or draft['revision'] != body.revision:
            raise HTTPException(409, 'Entwurf inzwischen geändert. Bitte neu laden.')
    try:
        # Keep the canonical source ACL and version locked until its private copy is published.
        with connection(user['id']) as db:
            actor = grant(db, user, 'drive')
            row = _consumer_file(db, file_id, actor)
            mobile_folder_access(db, user, row['data_owner'], row['folder_id'])
            if row['purpose'] != 'user' or row['trashed'] or not row['current']:
                raise HTTPException(404, 'Die Drive-Datei ist nicht mehr verfügbar.')
            if row['revision'] != body.file_revision:
                raise HTTPException(409, 'Die Drive-Datei wurde geändert. Bitte erneut auswählen.')
            try:
                directory = scratch()
            except RuntimeError:
                raise HTTPException(503, 'Für Drive-Anhänge fehlt ein verfügbarer separater Verarbeitungsbereich.') from None
            check_upload(identity, attachment_id, row['name'], body.revision, row['size'], user, directory=directory)
            with processing_slot(), tempfile.TemporaryFile(dir=directory) as output, open_content(file_id) as original:
                verified_copy(original, output, row, directory)
                return save_upload(identity, attachment_id, row['name'], output, body.revision, user,
                                   source=dict(id=str(row['id']), revision=row['revision'], version=row['version']))
    except ValueError:
        raise HTTPException(409, 'Der Dateiinhalt stimmt nicht mit dieser Fassung überein.') from None
    except OSError:
        raise HTTPException(503, 'Die Datei konnte nicht sicher übernommen werden. Bitte erneut versuchen.') from None


@router.get('/drive/{file_id}/link')
def drive_link(file_id:UUID,revision:int=Query(ge=1),user=Depends(current_user)):
    from .inbox_handoffs import grant
    from .files import _consumer_file,mobile_folder_access
    from .desktop_app_session import origin
    with connection(user['id']) as db:
        actor=grant(db,user,'drive')
        row=_consumer_file(db,file_id,actor)
        mobile_folder_access(db,user,row['data_owner'],row['folder_id'])
        if row['purpose']!='user' or row['trashed'] or not row['current']:
            raise HTTPException(404,'Die Drive-Datei ist nicht mehr verfügbar.')
        if row['revision']!=revision:
            raise HTTPException(409,'Die Drive-Datei wurde geändert. Bitte erneut auswählen.')
        return dict(url=origin()+'/?app=reader&file='+str(file_id),name=row['name'],id=file_id,revision=row['revision'])
