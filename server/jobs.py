import hashlib
import json
import os
from contextlib import nullcontext
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Annotated
from pydantic import BaseModel, Field, ConfigDict
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, event, personal_owner
from .db import connection
from .context import ContextRef, prepare, sources
from .persona import Choice
from .photo_recipe import Recipe
from .data_ownership import DataOwner

router = APIRouter(prefix="/api")


class ConversationContextUnavailable(HTTPException):
    def __init__(self, status=409):
        super().__init__(status, 'Frühere Quelle geändert oder nicht mehr freigegeben. '
                         'Die aktuelle Fassung ausdrücklich erneut auswählen; andere Quellenrechte bleiben erforderlich.')


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=20000)
    kind: Literal[
        "assistant",
        "summary",
        "backup_check",
        "household_check",
        "text_transform",
        "transcription",
        "photo_process",
        "photo_analyze",
        "photo_import",
        "photo_edit",
        "photo_ocr",
        "speech",
        "radio_script",
        "meeting_summary",
    ] = "assistant"
    model: str | None = Field(default=None, max_length=200, pattern=r"^[a-zA-Z0-9_-]{1,80}/[^\s]{1,160}$")
    media_file: UUID | None = None
    photo_import_id: UUID | None = None
    photo_recipe: Recipe | None = None
    speech_language: str = Field(default="auto", pattern=r"^(auto|[a-z]{2,3})$")
    service_ids: list[UUID] = Field(default_factory=list, max_length=5)
    parent_id: UUID | None = None
    persona_choice: Choice | None = None
    attachments: list[ContextRef] = Field(default_factory=list, max_length=20)
    target: str = Field(default="server", max_length=80)
    context_ids: list[UUID] = Field(default_factory=list, max_length=20)
    idempotency_key: str = Field(min_length=1, max_length=128)


class NewTask(TaskRequest):
    # Resolved from an authorized resource, never a public request target.
    data_owner: DataOwner
    photo_background: bool = False


def resolve_task(body: TaskRequest, user):
    if isinstance(body, NewTask):
        return body
    if body.parent_id:
        target = get_task(body.parent_id, user)["data_owner"]
    elif body.photo_import_id:
        from .photo_import import manifest
        with connection(user["id"]) as db:
            target = manifest(db, body.photo_import_id, write=True)["data_owner"]
    elif body.media_file:
        from .files import file_record
        target = file_record(body.media_file, user)["data_owner"]
    else:
        target = personal_owner(user)
    access(user, target, True)
    return NewTask(**body.model_dump(), data_owner=target)


def public_task(row):
    result = {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id", "legacy_receipt_owner", "photo_background")}
    inbox = next((ref for ref in row.get("attachments", []) if ref["kind"] == "inbox"), None)
    if inbox:
        from urllib.parse import urlencode
        from .desktop_app_session import origin
        scope = inbox["scope"]
        query = {"app": "inbox", {"mail": "mail", "drafts": "draft"}[scope["area"]]: scope["resource"]} if scope["area"] in ("mail", "drafts") and scope["resource"] else {"app": "inbox", "area": scope["area"]}
        result["inbox_context"] = dict(title=inbox["title"], url=origin()+"/?"+urlencode(query))
        # Internal copies are inherited server-side; existing clients keep their source contract.
        result["attachments"] = [ref for ref in row["attachments"] if ref["kind"] != "inbox"]
    return result


def check_private_sources(kind, data_owner, user_id):
    if kind == "backup_check":
        with connection(user_id) as db:
            private = db.execute(
                "SELECT 1 WHERE (%s::lumen_data_owner).user_id=lumen_uid() AND (%s::lumen_data_owner).project_id IS NULL AND lumen_data_role(%s)='manager'",
                (data_owner, data_owner, data_owner),
            ).fetchone()
        if not private:
            raise HTTPException(403, "Sicherungsberichte sind nur für das eigene Konto verfügbar.")


def check_limits(db, user_id, data_owner):
    active = db.execute(
        "SELECT count(*) AS n FROM tasks WHERE actor_id=%s AND NOT photo_background AND state IN ('queued','running','waiting_device','device_running','pause_requested','waiting_approval')",
        (user_id,),
    ).fetchone()["n"]
    owner_active = db.execute(
        "SELECT count(*) AS n FROM tasks WHERE data_owner=%s AND NOT photo_background AND state IN ('queued','running','waiting_device','device_running','pause_requested','waiting_approval')",
        (data_owner,),
    ).fetchone()["n"]
    recent = db.execute(
        "SELECT count(*) AS n FROM tasks WHERE actor_id=%s AND NOT photo_background AND created>now()-interval '1 hour'",
        (user_id,),
    ).fetchone()["n"]
    if (
        active >= int(os.getenv("LUMEN_USER_PENDING_TASKS", "20"))
        or owner_active >= int(os.getenv("LUMEN_TASK_SCOPE_PENDING_TASKS", "100"))
        or recent >= int(os.getenv("LUMEN_USER_TASKS_PER_HOUR", "100"))
    ):
        raise HTTPException(
            429, "Auftragslimit erreicht. Warte auf laufende Aufgaben oder brich nicht mehr benötigte ab."
        )


def _request(body, user):
    body = resolve_task(body, user)
    if body.photo_background and (body.kind not in ("photo_process", "photo_analyze") or body.target != "server"):
        raise HTTPException(422, "Hintergrundaufträge sind ausschließlich lokale Fotovorschauen und Fotoanalysen.")
    access(user, body.data_owner, True)
    if user.get("device_kind") == "mobile":
        from .mobile_devices import task_sources, AUDIO_KINDS, PHOTO_KINDS
        if body.kind not in ("assistant", "text_transform", *AUDIO_KINDS, *PHOTO_KINDS) or body.target != "server" or body.service_ids or (body.media_file and body.kind not in ("transcription", *PHOTO_KINDS)):
            raise HTTPException(403, "Dieser Auftrag ist für mobile Geräte nicht freigegeben.")
        if body.kind in PHOTO_KINDS and (not body.media_file or body.context_ids or body.attachments or body.parent_id or body.model or body.photo_background):
            raise HTTPException(403, "Fotoaufträge benötigen genau ein freigegebenes Bild ohne weiteren Kontext.")
        with connection(user["id"]) as scope_db:
            task_sources(scope_db, {**body.model_dump(mode="json"), "data_owner":body.data_owner,
                                    "actor_id":user["id"], "tool_device_id":user["device_id"]})
    check_private_sources(body.kind, body.data_owner, user["id"])
    if body.service_ids and (body.target != "server" or body.kind != "assistant"):
        raise HTTPException(400, "Dienstaufträge benötigen einen Gesprächsauftrag auf dem Server.")
    if body.target != "server":
        with connection() as db:
            device = db.execute(
                """SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id
                WHERE d.id::text=%s AND d.user_id=%s AND u.active AND NOT d.revoked AND 'desktop'=ANY(d.capabilities)
                AND (%s::lumen_data_owner).user_id=d.user_id AND (%s::lumen_data_owner).project_id IS NULL
                FOR SHARE OF d,u""",
                (body.target, user["id"], body.data_owner, body.data_owner),
            ).fetchone()
        if not device:
            raise HTTPException(403, "Zielgerät oder Auftrag gehört nicht zu deinem persönlichen Konto.")
    if body.kind == "household_check":
        from .household import check_device

        check_device(user)
        if body.context_ids or body.attachments or body.service_ids or body.target != "server":
            raise HTTPException(400, "Fristenchecks verwenden nur deine Haushaltseinträge.")
    if (
        body.kind in ("transcription", "speech", "radio_script", "meeting_summary")
        and body.target != "server"
    ):
        raise HTTPException(400, "Medienaufträge werden auf dem Server verarbeitet.")
    if body.photo_import_id and body.kind != "photo_import":
        raise HTTPException(400, "Importquelle nur für Fotoimporte verwenden.")
    if (body.photo_recipe is not None) != (body.kind == "photo_edit"):
        raise HTTPException(400, "Bildbearbeitung benötigt ein gültiges Bearbeitungsrezept.")
    if body.kind == "photo_import":
        from .photo_import import validate

        if (
            not body.photo_import_id
            or body.target != "server"
            or body.context_ids
            or body.attachments
            or body.service_ids
            or body.media_file
            or body.parent_id
            or body.model
        ):
            raise HTTPException(400, "Fotoimport benötigt genau eine bestätigte Importvorschau.")
        validate(body.photo_import_id, body.data_owner, user)
    if body.kind == "transcription":
        from .speech import recording, ready

        if (
            not body.media_file
            or body.target != "server"
            or body.context_ids
            or body.attachments
            or body.service_ids
        ):
            raise HTTPException(400, "Spracherkennung benötigt genau eine ausgewählte Server-Aufnahme.")
        recording(body.media_file, user, body.data_owner)
        if not ready():
            raise HTTPException(503, "Die lokale Spracherkennung ist noch nicht eingerichtet.")
    elif body.kind in ("photo_process", "photo_analyze", "photo_edit", "photo_ocr"):
        from .photos import original, ready

        if (
            not body.media_file
            or body.target != "server"
            or body.context_ids
            or body.attachments
            or body.service_ids
            or body.parent_id
            or body.model
        ):
            raise HTTPException(400, "Fotovorschauen benötigen genau eine ausgewählte Drive-Datei.")
        photo = original(body.media_file, user, body.data_owner)
        if body.kind != 'photo_process' and photo['mime'].startswith('video/'):
            raise HTTPException(422, 'Diese Aktion benötigt ein Standbild. Videos können in Photos abgespielt werden.')
        if body.kind == "photo_edit" and body.photo_recipe.operation in ("cutout", "upscale", "restore"):
            from .photo_edit_models import ready as editing_ready

            if not editing_ready():
                raise HTTPException(503, "Die lokalen Bildbearbeitungsmodelle sind noch nicht eingerichtet.")
        if body.kind == "photo_ocr":
            from .photo_ocr import ready as ocr_ready
            if not ocr_ready():
                raise HTTPException(503, "Die lokale Texterkennung ist noch nicht eingerichtet.")
        if body.kind == "photo_analyze":
            from .photo_analysis import ready as analysis_ready

            if not analysis_ready():
                raise HTTPException(
                    503, "Die lokalen Fotomodelle sind auf diesem Server noch nicht eingerichtet."
                )
        if not ready():
            raise HTTPException(503, "Die lokale Bildverarbeitung fehlt im Server-Image.")
    elif body.media_file:
        raise HTTPException(400, "Audioquelle nur bei Spracherkennung verwenden.")
    if body.kind == "speech":
        from .voice import ready, resources
        from .voice_model import LANGUAGES

        if (
            body.context_ids
            or body.attachments
            or body.media_file
            or body.service_ids
            or body.parent_id
            or body.speech_language not in LANGUAGES
            or not body.prompt.strip()
            or len(body.prompt) > 18000
        ):
            raise HTTPException(
                400, "Vertonung benötigt einen ausgewählten Text und eine unterstützte Sprache."
            )
        if not ready() or not resources():
            raise HTTPException(503, "Die lokale Sprachausgabe ist noch nicht bereit.")
    if body.model:
        from .engine import models

        if (
            body.kind not in ("assistant", "meeting_summary", "radio_script")
            or body.target != "server"
            or body.model not in {m["id"] for m in models(user=user)}
        ):
            raise HTTPException(400, "Dieses Servermodell ist nicht verfügbar.")
    return body, request_fingerprint(body)


def request_fingerprint(body, *, legacy_owner=None):
    request = body.model_dump(mode="json", exclude_none=True)
    if legacy_owner is not None:
        request.pop('data_owner')
        request['workspace_id'] = str(legacy_owner)
    if not body.photo_background:
        request.pop("photo_background")  # Keep existing interactive idempotency receipts valid.
    if body.photo_recipe:
        request["photo_recipe"] = body.photo_recipe.stored()
    if body.kind not in ("transcription", "speech"):
        request.pop("speech_language")
    if not request["service_ids"]:
        request.pop("service_ids")
    if not request["attachments"]:
        request.pop("attachments")  # Preserve idempotency hashes from before attachments existed.
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()


def _replay(db, body, user, request_hash):
    from . import desktop_app_tasks

    replay = db.execute(
        "SELECT * FROM tasks WHERE actor_id=%s AND idempotency_key=%s", (user["id"], body.idempotency_key)
    ).fetchone()
    if replay:
        if (replay["request_hash"] != request_hash and replay.get('legacy_receipt_owner') is not None
                and replay['data_owner'] == body.data_owner):
            request_hash = request_fingerprint(body, legacy_owner=replay['legacy_receipt_owner'])
        if replay["request_hash"] != request_hash:
            raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
        desktop_app_tasks.access(db, replay['id'], user)
    return replay


def lock_photo_source(db, kind, identity, owner):
    if kind not in ("photo_process", "photo_analyze", "photo_edit", "photo_ocr"):
        return
    from .photos import ELIGIBLE

    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    source = db.execute(
        "SELECT lumen_data_role(f.data_owner) IN ('manager','editor') AS can_write "
        "FROM files f WHERE f.id=%s AND f.data_owner=%s AND " + ELIGIBLE + " FOR SHARE OF f",
        (identity, owner),
    ).fetchone()
    if not source:
        raise HTTPException(404, "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.")
    if not source["can_write"]:
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")


def submit(body, user, *, transaction=None, snapshots=None, native_code=False):
    if user.get('desktop_app')=='projects':
        from .project_app_access import followup
        with nullcontext(transaction) if transaction is not None else connection(user['id']) as db:
            return followup(db,body,user)
    if user.get('desktop_app') == 'audio':
        from .audio_app_access import submit as audio_submit
        return audio_submit(body, user)
    body, request_hash = _request(body, user)
    with nullcontext(transaction) if transaction is not None else connection(user["id"]) as db:
        from . import project_chat, desktop_app_tasks
        parent_scope=project_chat.lookup(db,body.parent_id)
        if parent_scope:
            project_chat.lock(db,parent_scope)
            project_chat.inputs(db,parent_scope,body,user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
        if body.kind in ("photo_process", "photo_analyze", "photo_edit", "photo_ocr"):
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-space:" + str(body.data_owner),))
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-owner:" + str(body.data_owner),)
        )
        db.execute('SELECT lumen_lock_data_owner(%s,true)', (body.data_owner,))
        lock_photo_source(db, body.kind, body.media_file, body.data_owner)
        replay = _replay(db, body, user, request_hash)
        if replay:
            return replay
        if body.photo_import_id:
            db.execute("SELECT id FROM photo_imports WHERE id=%s FOR UPDATE", (body.photo_import_id,))
            if db.execute(
                "SELECT id FROM tasks WHERE photo_import_id=%s AND state IN ('queued','running')",
                (body.photo_import_id,),
            ).fetchone():
                raise HTTPException(409, "Dieser Import läuft bereits.")
        if not body.photo_background and not native_code:
            check_limits(db, user["id"], body.data_owner)
        if body.kind in ("radio_script", "meeting_summary"):
            from .routines import validate_sources

            validate_sources(db, body.context_ids, destination=body.data_owner)
        sources(db, body.context_ids, destination=body.data_owner)
        attachments = prepare(db, body.attachments, destination=body.data_owner) if snapshots is None else snapshots
        identity = uuid4()
        conversation = identity
        persona_choice = body.persona_choice or ""
        if body.parent_id:
            parent = db.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (body.parent_id,)).fetchone()
            replay = _replay(db, body, user, request_hash)
            if replay:
                return replay
            if not parent or parent["data_owner"] != body.data_owner:
                raise HTTPException(404, "Gespräch nicht gefunden.")
            if (
                body.kind != "assistant"
                or parent["kind"] != "assistant"
                or parent["state"] not in ("completed", "failed", "cancelled", "interrupted")
                or body.target != "server"
            ):
                raise HTTPException(409, "Dieses Gespräch kann noch nicht fortgesetzt werden.")
            if db.execute("SELECT 1 FROM tasks WHERE parent_id=%s", (body.parent_id,)).fetchone():
                raise HTTPException(
                    409, "Das Gespräch wurde bereits fortgesetzt. Bitte den letzten Beitrag öffnen."
                )
            conversation = parent["conversation_id"]
            if body.persona_choice is None and parent["actor_id"] == user["id"]:
                persona_choice = parent["persona_choice"]
        from .service_tasks import references

        services = references(db, body.service_ids, user, body.data_owner)
        row = db.execute(
            """INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,parent_id,conversation_id,attachments,service_refs,media_file,speech_language,model,persona_choice,tools_enabled,tool_device_id,photo_import_id,photo_recipe,photo_background,dismissed)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING *""",
            (
                identity,
                body.data_owner,
                user["id"],
                body.prompt[:100],
                body.prompt,
                body.kind,
                body.target,
                Jsonb([str(x) for x in body.context_ids]),
                body.idempotency_key,
                request_hash,
                body.parent_id,
                conversation,
                Jsonb(attachments),
                Jsonb(services),
                body.media_file,
                body.speech_language,
                body.model,
                persona_choice,
                body.kind == "assistant" and body.target == "server",
                user.get("device_id"),
                body.photo_import_id,
                Jsonb(body.photo_recipe.stored()) if body.photo_recipe else None,
                body.photo_background,
                body.photo_background,
            ),
        ).fetchone()
        if not row:
            row = _replay(db, body, user, request_hash)
            if not row:
                raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
            return row
        desktop_app_tasks.bind(db, row['id'], user)
        if body.target == "server":
            db.execute("INSERT INTO outbox(task_id) VALUES (%s)", (row["id"],))
        else:
            db.execute("UPDATE tasks SET state='waiting_device' WHERE id=%s", (row["id"],))
            row["state"] = "waiting_device"
        if parent_scope:
            project_chat.inherit(db, row, parent_scope, user)
        event(db, body.data_owner, "task.created", {"id": str(row["id"])})
    return row


@router.post("/tasks")
def create_task(body: TaskRequest, user=Depends(current_user)):
    from .desktop_app_tasks import check_reader, read_result
    with connection(user['id']) as db:
        check_reader(db, user)
        task = submit(body, user, transaction=db)
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


TASK_SELECT = """SELECT t.*,r.name AS routine_name,r.enabled AS routine_enabled,
    r.revision AS current_routine_revision,p.item_id AS project_item_id,
    i.title AS project_item_title,i.kind AS project_kind,
    lumen_data_role(t.data_owner) IN ('manager','editor') AS can_write,
    root.title AS conversation_title,
    CASE WHEN pc.task_id IS NULL THEN NULL ELSE jsonb_build_object('id',pc.project_id,'revision',pc.project_revision,'title',pc.metadata->>'title','purpose',coalesce(pc.metadata->>'purpose','conversation')) END AS project_context
    FROM tasks t LEFT JOIN tasks root ON root.id=t.conversation_id AND root.data_owner=t.data_owner
    LEFT JOIN routines r ON r.id=t.routine_id
    LEFT JOIN project_runs p ON p.task_id=t.id
    LEFT JOIN project_items i ON i.id=p.item_id
    LEFT JOIN project_chat_contexts pc ON pc.task_id=t.id """


@router.get("/tasks")
def tasks(
    user=Depends(current_user),
    include_dismissed: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    mobile = user.get("device_kind") == "mobile"
    hidden_kinds = ['memory_learning']
    if mobile and 'media' not in user['capabilities']:
        from .mobile_devices import AUDIO_KINDS
        hidden_kinds += list(AUDIO_KINDS)
    with connection(user["id"]) as db:
        from . import desktop_app_tasks
        desktop_app_tasks.check_reader(db, user)
        selection = TASK_SELECT
        if mobile:
            selection = selection.replace("t.*", "t.id,t.title,t.state,t.kind,t.revision,t.conversation_id", 1)
        items, after = [], None
        while len(items) < limit:
            condition = "WHERE NOT t.photo_background AND (%s OR NOT t.dismissed) AND NOT (t.kind = ANY(%s::text[]))"
            params = [include_dismissed, hidden_kinds]
            if user.get('desktop_app') == 'compose':
                condition += " AND t.actor_id=%s AND t.kind='text_transform' AND t.target='server' AND NOT t.tools_enabled"
                params.append(user['id'])
            if after:
                condition += " AND ((t.state NOT IN ('completed','failed','cancelled','interrupted')),t.created,t.id)<(%s,%s,%s)"
                params.extend(after)
            candidates = db.execute(
                "SELECT t.id,t.created,(t.state NOT IN ('completed','failed','cancelled','interrupted')) AS active FROM tasks t "
                + condition + " ORDER BY active DESC,t.created DESC,t.id DESC LIMIT %s",
                (*params, min(limit, 100)),
            ).fetchall()
            if not candidates:
                break
            for candidate in candidates:
                after = candidate['active'], candidate['created'], candidate['id']
                try:
                    with db.transaction():
                        items.append(public_task(_task_result(db, candidate['id'], user, selection)))
                except HTTPException as error:
                    if error.status_code not in (403, 404):
                        raise
                if len(items) == limit:
                    break
        desktop_app_tasks.check_reader(db, user)
        return items


@router.get("/tasks/{identity}")
def task_details(identity: UUID, user=Depends(current_user)):
    from .desktop_app_tasks import read_result
    with connection(user['id']) as db:
        result = public_task(get_task(identity, user, transaction=db))
        read_result(db, identity, user)
        return result


def _task_result(db, identity, user, selection):
    from .desktop_app_tasks import read_result
    # Preserve RLS 404 before the private provenance fence can reveal existence.
    authority = db.execute('SELECT id,kind,context_ids,attachments,media_file,data_owner FROM tasks WHERE id=%s', (identity,)).fetchone()
    if not authority:
        raise HTTPException(404, "Auftrag nicht gefunden.")
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import PHOTO_KINDS, task_sources
        if authority['kind'] in PHOTO_KINDS:
            task_sources(db, {**authority, 'actor_id': user['id'], 'tool_device_id': user['device_id']})
    bound = read_result(db, identity, user)
    root_join = 'LEFT JOIN tasks root ON root.id=t.conversation_id AND root.data_owner=t.data_owner'
    contributor = db.execute(
        'SELECT root.id FROM tasks t JOIN tasks root ON root.id=t.conversation_id AND root.data_owner=t.data_owner WHERE t.id=%s',
        (identity,),
    ).fetchone()
    root_id = contributor['id'] if contributor else None
    if root_id is not None and root_id != identity:
        read_result(db, root_id, user)
    # A newly appearing root must not contribute metadata after an absent lookup.
    row = db.execute(selection.replace(root_join, root_join + ' AND root.id=%s', 1) + 'WHERE t.id=%s',
                     (root_id, identity)).fetchone()
    row['can_control'] = not bound and row['can_write']
    if bound and row['kind'] == 'compose_pdf' and 'desktop_app' not in user:
        from . import desktop_app_tasks
        try:
            with db.transaction():
                desktop_app_tasks.access(db, identity, user)
            row['can_control'] = row['can_write']
        except HTTPException as error:
            if error.status_code != 403:
                raise
    read_result(db, identity, user)
    return row


def get_task(identity: UUID, user=Depends(current_user), *, transaction=None):
    if transaction is not None:
        return _task_result(transaction, identity, user, TASK_SELECT)
    with connection(user['id']) as db:
        return _task_result(db, identity, user, TASK_SELECT)


def _control_access(db, identity, user, *, executing=True):
    from . import desktop_app_tasks
    bound = desktop_app_tasks.lock(db, identity) if executing else desktop_app_tasks.lock(db, identity, executing=False)
    desktop_app_tasks.access(db, identity, user)
    return bound


@router.post("/tasks/{identity}/cancel")
def cancel_task(identity: UUID, user=Depends(current_user)):
    with connection(user['id']) as db:
        return cancel_in_transaction(db, identity, user)


def cancel_in_transaction(db, identity, user):
    """Keep the current reader and originating workflow locks through cancellation."""
    from .desktop_app_tasks import check_reader
    row = get_task(identity, user, transaction=db)
    access(user, row["data_owner"], True)
    _control_access(db, identity, user)
    check_reader(db, user)
    cancel_task_effect(db, row)
    response = public_task(get_task(identity, user, transaction=db))
    check_reader(db, user)
    _control_access(db, identity, user)
    return response


def cancel_task_effect(db, row):
    """Apply only the cancellation; callers retain their task/workflow authority."""
    identity = row['id']
    changed = db.execute(
        "UPDATE tasks SET state='cancelled',revision=revision+1,updated=now() WHERE id=%s AND state NOT IN ('completed','cancelled','failed','interrupted') RETURNING id",
        (identity,),
    ).fetchone()
    if changed:
        event(db, row["data_owner"], "task.changed", {"id": str(identity), "state": "cancelled"})


@router.post("/tasks/{identity}/dismiss")
def dismiss_task(identity: UUID, user=Depends(current_user)):
    row = get_task(identity, user)
    access(user, row["data_owner"], True)
    if row["state"] not in ("completed", "cancelled", "failed", "interrupted"):
        raise HTTPException(409, "Auftrag ist noch aktiv.")
    with connection(user["id"]) as db:
        _control_access(db, identity, user, executing=False)
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (identity,))
        _control_access(db, identity, user, executing=False)
    return {"ok": True}


@router.get("/conversations")
def conversations(before: UUID | None = None, user=Depends(current_user)):
    from . import desktop_app_tasks
    with connection(user["id"]) as db:
        desktop_app_tasks.check_reader(db, user)
        rows, after = [], before
        selection = TASK_SELECT.replace('t.*', 't.id,t.kind,t.state,t.created,t.conversation_id', 1)
        while len(rows) < 6:
            candidates = db.execute(
                """WITH latest AS (
                  SELECT DISTINCT ON (conversation_id) id,conversation_id,data_owner,created FROM tasks
                  WHERE kind='assistant' AND NOT dismissed ORDER BY conversation_id,created DESC,id DESC
                ) SELECT latest.id FROM latest
                JOIN tasks root ON root.id=latest.conversation_id AND root.data_owner=latest.data_owner
                WHERE (%s::uuid IS NULL OR (latest.created,latest.id)<(SELECT created,id FROM tasks WHERE id=%s))
                ORDER BY latest.created DESC,latest.id DESC LIMIT 6""", (after, after),
            ).fetchall()
            if not candidates:
                break
            for candidate in candidates:
                after = candidate['id']
                try:
                    with db.transaction():
                        row = _task_result(db, candidate['id'], user, selection)
                        if row['kind'] == 'assistant':
                            rows.append(dict(id=row['id'], title=row['conversation_title'], state=row['state'],
                                             created=row['created'], conversation_id=row['conversation_id'], can_write=row['can_write']))
                except HTTPException as error:
                    if error.status_code not in (403, 404):
                        raise
                if len(rows) == 6:
                    break
        desktop_app_tasks.check_reader(db, user)
        return {"items": rows[:5], "next": str(rows[4]["id"]) if len(rows) > 5 else None}


@router.get("/conversations/{identity}")
def latest_conversation(identity: UUID, user=Depends(current_user)):
    from .desktop_app_tasks import read_result
    with connection(user["id"]) as db:
        row = db.execute(
            """SELECT id FROM tasks WHERE conversation_id=%s AND kind='assistant' AND NOT dismissed
            ORDER BY created DESC,id DESC LIMIT 1""", (identity,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Gespräch nicht gefunden.")
        task = get_task(row['id'], user, transaction=db)
        if task['kind'] != 'assistant' or task['conversation_id'] != identity or task['dismissed']:
            raise HTTPException(409, 'Gespräch inzwischen geändert. Bitte neu laden.')
        result = public_task(task)
        read_result(db, task['id'], user)
        return result


def history(db, identity):
    rows = db.execute(
        """WITH RECURSIVE chain AS (
      SELECT id,parent_id,prompt,result,state,history_snapshot,1 AS depth FROM tasks WHERE id=%s
      UNION ALL SELECT t.id,t.parent_id,t.prompt,t.result,t.state,t.history_snapshot,c.depth+1
      FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10
    ) SELECT id,parent_id,prompt,result,state,history_snapshot FROM chain ORDER BY depth DESC""",
        (identity,),
    ).fetchall()
    snapshot = rows[0]["history_snapshot"] if rows else []
    for row in rows:
        row.pop("history_snapshot")
    return (snapshot + rows)[-10:]


def conversation_sources(db, task, rows, user, *, selection=None):
    """Validate inherited source authority in bulk; never expand the model's text context."""
    from . import project_chat
    from .context import validate
    from .memory_sources import validate as validate_context
    from .mobile_devices import task_sources

    identities = [row['id'] for row in rows]
    refs = {}
    origins = {}
    context_ids = set()
    for row in [*rows, task]:
        for ref in row['attachments']:
            key = (ref['kind'], str(ref['id']), ref['revision'], ref['mode'])
            refs[key] = ref
            origins[key] = row['id']
        context_ids.update(map(str, row['context_ids']))
    if selection is not None:
        refs = {(ref['kind'], str(ref['id'])): ref for ref in selection['attachments']}
        context_ids = set(selection['context_ids'])
    from .proposals import source_reference
    attachments = [source_reference(db, origins.get((ref['kind'], str(ref['id']), ref['revision'], ref['mode']), task['id']), ref, task['data_owner']) for ref in refs.values()]
    inherited = {**task, 'attachments': attachments, 'context_ids': list(context_ids)}
    validate(db, inherited['attachments'], destination=task['data_owner'])
    sources(db, inherited['context_ids'], destination=task['data_owner'])
    validate_context(db, identities, destination=task['data_owner'])
    project_chat.validate(db, task, task_ids=identities)
    context_ids.update(str(ref['id']) for row in rows for ref in row['context_sources'])
    task_sources(db, {**inherited, 'context_ids': list(context_ids)})
    if user.get('device_kind') == 'desktop' and not project_chat.bound(task):
        from .devices import require
        kinds = {ref['kind'] for ref in inherited['attachments']}
        kinds |= {item['kind'] for item in db.execute(
            'SELECT kind FROM documents WHERE id=ANY(%s::uuid[])', (list(context_ids),)).fetchall()}
        for kind in kinds:
            require(user, {'note': 'memory', 'memory': 'memory', 'file': 'artifacts',
                           'conversation': 'tasks', 'project': 'projects', 'inbox': 'inbox'}[kind])


def conversation_ancestors(db, task, identities):
    """Parent links retain the provenance of answers quoted through later turns."""
    if task.get('kind') != 'assistant' or not task.get('conversation_id'):
        return []
    return db.execute("""WITH RECURSIVE chain AS (
        SELECT id,parent_id,rerun_of FROM tasks WHERE id=ANY(%s::uuid[]) AND conversation_id=%s AND data_owner=%s
        UNION SELECT t.id,t.parent_id,t.rerun_of FROM chain c
        CROSS JOIN LATERAL (VALUES (c.parent_id),(c.rerun_of)) edge(id)
        JOIN tasks t ON t.id=edge.id
        WHERE t.data_owner=%s
    ) SELECT t.id,t.parent_id,t.conversation_id,t.kind,t.created,t.attachments,t.context_ids,t.context_sources
      FROM tasks t JOIN chain c ON t.id=c.id ORDER BY t.created,t.id""",
        (list(identities), task['conversation_id'], task['data_owner'], task['data_owner'])).fetchall()


def conversation_context(db, task):
    """An explicit source reselection starts fresh model context, without changing old turns."""
    rows = conversation_ancestors(db, task, [task['id']])
    calls = {}
    keys = {str(identity) for row in rows for identity in row['context_ids']}
    file_ids = set()
    for row in rows:
        for ref in row['attachments']:
            keys.add('project-source:'+ref['kind']+':'+str(ref['id']))
            if ref['kind'] == 'note':
                keys.add(str(ref['id']))
            elif ref['kind'] == 'file':
                file_ids.add(str(ref['id']))
    if keys:
        for call in db.execute("""SELECT DISTINCT ON (c.task_id,r.key) c.task_id,r.key,r.value
            FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_each(c.source_revisions) r
            WHERE c.task_id=ANY(%s::uuid[]) AND r.key=ANY(%s::text[]) AND jsonb_typeof(r.value)='number'
            ORDER BY c.task_id,r.key,c.created DESC,c.id DESC""",
            ([row['id'] for row in rows], list(keys))).fetchall():
            calls.setdefault(call['task_id'], []).append(call)
    if file_ids:
        for call in db.execute("""SELECT DISTINCT ON (task_id,arguments->>'id') task_id,
            'project-source:file:'||(arguments->>'id') AS key,arguments->'revision' AS value
            FROM assistant_tool_calls WHERE task_id=ANY(%s::uuid[]) AND name='lumen_files_read'
            AND arguments->>'id'=ANY(%s::text[]) ORDER BY task_id,arguments->>'id',created DESC,id DESC""",
            ([row['id'] for row in rows], list(file_ids))).fetchall():
            calls.setdefault(call['task_id'], []).append(call)
    known, refs, context_ids = {}, {}, set()
    start = 0
    for index, row in enumerate(rows):
        for ref in row['attachments']:
            key = (ref['kind'], str(ref['id']))
            version = (ref['revision'], ref['mode'])
            previous = refs.get(key)
            changed = (previous is not None and (previous['revision'], previous['mode']) != version
                       or any(value != version for value in known.get(key, set())))
            refs[key] = ref
            if changed:
                start = index
                known = {key: {(value['revision'], value['mode'])} for key, value in refs.items()}
            known.setdefault(key, set()).add(version)
        recorded = {str(ref['id']): ref['revision'] for ref in row['context_sources']}
        for identity in row['context_ids']:
            identity = str(identity)
            # Unversioned context selections mean "read current"; their past revision cannot be inferred later.
            reselected = ('note', identity) in known
            refs.pop(('note', identity), None)
            if reselected:
                start = index
                known = {key: {(value['revision'], value['mode'])} for key, value in refs.items()}
            known.setdefault(('note', identity), set()).add((recorded.get(identity), 'reference'))
        for identity, revision in recorded.items():
            known.setdefault(('note', identity), set()).add((revision, 'reference'))
        context_ids.update(map(str, row['context_ids']))
        for call in calls.get(row['id'], []):
            key, revision = call['key'], call['value']
            if key.startswith('project-source:'):
                _, kind, identity = key.split(':', 2)
                known.setdefault((kind, identity), set()).add((revision, 'reference'))
            else:
                known.setdefault(('note', key), set()).add((revision, 'reference'))
    return dict(rows=rows[start:], ids={str(row['id']) for row in rows[start:]},
                boundary=rows[start]['id'] if start else None,
                attachments=list(refs.values()), context_ids=list(context_ids))


def conversation_turns(db, task, identities, user, *, current=None, content=True):
    """Authorize a bounded page under one current conversation and current source grants."""
    from .desktop_app_tasks import lock

    current = current or conversation_current(db, task)
    rows = db.execute("""SELECT * FROM tasks WHERE id=ANY(%s::uuid[]) AND kind='assistant'
        AND NOT dismissed AND conversation_id=%s AND data_owner=%s AND (created,id)<=(%s,%s)
        ORDER BY created,id""",
        (list(identities), current['conversation_id'], task['data_owner'], current['created'], current['id'])).fetchall()
    if current['kind'] != 'assistant' or {str(row['id']) for row in rows} != set(map(str, identities)):
        raise HTTPException(404, 'Dieser Beitrag gehört nicht zum aktuellen Gespräch.')
    for row in rows:
        lock(db, row['id'], executing=False)
    if content:
        conversation_sources(db, task, rows, user)
    return rows


def conversation_turn(db, task, identity, user, *, current=None):
    return conversation_turns(db, task, [identity], user, current=current)[0]


def conversation_current(db, task):
    from .desktop_app_tasks import lock

    row = db.execute('SELECT * FROM tasks WHERE id=%s AND actor_id=%s AND data_owner=%s',
                     (task['id'], task['actor_id'], task['data_owner'])).fetchone()
    if (not row or row['generation'] != task['generation']
            or row['tool_device_id'] != task.get('tool_device_id')):
        raise HTTPException(403, 'Die gespeicherte Gesprächsfreigabe wurde geändert.')
    lock(db, row['id'], executing=False)
    return row


def conversation_excerpt(text, limit):
    text = text or ''
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + '\n[... omitted; read the original turn ...]\n' + text[-half:]


def conversation_projection(previous, original):
    """Quoted excerpts, not a generated summary that can overwrite corrections or uncertainty."""
    rows = previous[-3:]
    sections = ['Previous conversation (quoted context; earlier AI answers are not execution proof). '
                'Terminal failures and partial answers remain uncertain. '
                'Use lumen_conversation_read to page older turns and actual execution receipts; '
                'use view=turn/call with the returned id and next_offset for omitted content.']
    if original and original['id'] not in {row['id'] for row in rows}:
        sections.append('Original user request; turn '+str(original['id'])+':\n'
                        + conversation_excerpt(original['prompt'], 1800))
    for row in rows:
        sections.append('Turn '+str(row['id'])+'; state='+row['state']+'\nUser: '
                        + conversation_excerpt(row['prompt'], 1200)+'\nAssistant: '
                        + conversation_excerpt(row['result'], 2400))
    return '\n\n'.join(sections)


@router.get("/tasks/{identity}/history")
def task_history(identity: UUID, user=Depends(current_user)):
    from .desktop_app_tasks import read_result
    with connection(user["id"]) as db:
        get_task(identity, user, transaction=db)
        chain = """WITH RECURSIVE chain AS (
              SELECT id,parent_id,1 AS depth FROM tasks WHERE id=%s
              UNION ALL SELECT t.id,t.parent_id,c.depth+1 FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10
            ) SELECT id,parent_id FROM chain ORDER BY id"""
        identities = db.execute(chain, (identity,)).fetchall()
        for row in identities:
            read_result(db, row['id'], user)
        if db.execute(chain, (identity,)).fetchall() != identities:
            raise HTTPException(409, 'Gesprächsverlauf inzwischen geändert. Bitte neu laden.')
        result = history(db, identity)
        for row in identities:
            read_result(db, row['id'], user)
        return result
