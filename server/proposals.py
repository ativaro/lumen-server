"""Immutable note changes with explicit approval and original task authority."""

from uuid import UUID, uuid4
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from psycopg.errors import InsufficientPrivilege
from .auth import current_user
from .content import access, event, personal_owner
from .context import ensure_audience
from .db import connection
from .jobs import get_task, _control_access
from .memory_sync import Metadata

router = APIRouter(prefix="/api")


class Proposal(BaseModel):
    operation: Literal["remember", "forget"] = "remember"
    memory_meta: Metadata | None = None
    document_id: UUID | None = None
    document_revision: int = Field(default=0, ge=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=16000)
    reason: str = Field(default="", max_length=2000)
    manual_review: bool = False
    related_notes: list[UUID] = Field(default_factory=list, max_length=8)


def public(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


def write_destination(db, user, document_id):
    if document_id is None:
        return personal_owner(user)
    row = db.execute("SELECT data_owner FROM documents WHERE id=%s AND NOT deleted", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Freigegebener Eintrag nicht gefunden.")
    access(user, row["data_owner"], True)
    return row["data_owner"]


def mobile_access(db, user, proposal, *, writing=False):
    if user.get("device_kind") != "mobile":
        return
    from .mobile_devices import area, lock as mobile_lock

    required = {"tasks", "notes" if proposal["before"].get("kind") == "note" else "memory_sync"}
    if proposal["before"].get("review", {}).get("targets"):
        required.add("notes")
    for name in sorted(required):
        area(user, name)
        if writing:
            mobile_lock(db, user, name)


def _task_write(db, identity, user, generation=None, *, recovery=False):
    from .code_app_access import proposal_task
    device = proposal_task(db, identity, recovery=recovery)
    if device is not None:
        if generation is None:
            from .desktop_app_tasks import check_reader
            check_reader(db, user)
        return device
    if generation is None:
        bound = _control_access(db, identity, user)
    else:
        from .desktop_app_tasks import lock
        bound = lock(db, identity)
    if bound:
        raise HTTPException(403, 'Dieser Textauftrag erlaubt keine taskgebundenen Vorschlagsänderungen.')


def _target_access(db, device, before):
    if device is None:
        return
    areas = {'memory'}
    if before.get('kind') == 'note' or before.get('review', {}).get('targets'):
        areas.add('notes')
    try:
        with db.transaction():
            for area in sorted(areas):
                db.execute('SELECT lumen_lock_desktop_device(%s,%s)', (device, area))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Das Ziel des Vorschlags ist für das ursprüngliche Code-Gerät nicht freigegeben.') from None


def accepted_revision(db, task_id, source, revision):
    """Only this actor's exact approved CAS writes may succeed its earlier read.

    A manual edit creates a missing revision edge. Current title/body and the
    current document revision must also match; consent is checked by sources().
    """
    return db.execute(
        """WITH RECURSIVE accepted(revision,title,body) AS (
          SELECT %s::int,NULL::text,NULL::text UNION
          SELECT p.document_revision+CASE WHEN p.state='undone' THEN 2 ELSE 1 END,
            CASE WHEN p.state='undone' THEN p.before->>'title' ELSE p.title END,
            CASE WHEN p.state='undone' THEN p.before->>'body' ELSE p.body END
          FROM proposals p JOIN accepted a ON p.document_revision=a.revision
          WHERE p.task_id=%s AND p.document_id=%s AND p.author_id=lumen_uid()
          AND p.applied_by=lumen_uid() AND p.operation='remember'
          AND (p.state='applied' OR p.state='undone' AND p.before->>'kind'='note')
        ) SELECT 1 FROM documents d JOIN accepted a
          ON a.revision=d.revision AND a.title=d.title AND a.body=d.body
          WHERE d.id=%s AND d.revision=%s AND NOT d.deleted FOR SHARE OF d""",
        (revision, task_id, source['id'], source['id'], source['revision']),
    ).fetchone() is not None


def source_reference(db, task_id, ref, destination):
    """Validate against an exact own approved successor without rewriting saved references."""
    if ref['kind'] == 'note' and ref['mode'] == 'reference':
        from .context import sources
        current = sources(db, [ref['id']], destination=destination)[0]
        if current['revision'] != ref['revision'] and accepted_revision(db, task_id, current, ref['revision']):
            return {**ref, 'revision': current['revision']}
    return ref


@router.get("/tasks/{identity}/proposals")
def proposals(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        if not db.execute('SELECT id FROM tasks WHERE id=%s', (identity,)).fetchone():
            raise HTTPException(404, 'Auftrag nicht gefunden.')
        from .code_app_access import proposal_task
        device = proposal_task(db, identity)
        if device is None:
            get_task(identity, user, transaction=db)
        else:
            from .desktop_app_tasks import check_reader
            check_reader(db, user)
        result = []
        for row in db.execute("SELECT *,expires<=now() AS expired FROM proposals WHERE task_id=%s ORDER BY created", (identity,)).fetchall():
            try:
                _target_access(db, device, row['before'])
                mobile_access(db, user, row)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                continue
            result.append(public(row))
        return result


@router.post("/tasks/{identity}/proposals")
def propose(identity: UUID, body: Proposal, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["data_owner"], True)
    with connection(user["id"]) as db:
        device = _task_write(db, task['id'], user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('proposal-task:' + str(identity),))
        from .memory_lifecycle import lock

        storage = write_destination(db, user, body.document_id)
        if body.document_id:
            ensure_audience(db, [storage], task["data_owner"])
        audience_expanded = False
        try:
            ensure_audience(db, [task["data_owner"]], storage)
        except HTTPException as error:
            if error.status_code != 403:
                raise
            audience_expanded = True
        for boundary in sorted({str(storage), str(task["data_owner"])}):
            lock(db, boundary)
        if (
            db.execute("SELECT count(*) AS n FROM proposals WHERE task_id=%s", (identity,)).fetchone()["n"]
            >= 10
        ):
            raise HTTPException(409, "Maximal zehn Änderungsvorschläge pro Auftrag.")
        if body.memory_meta and body.memory_meta.automatic:
            from .memory_lifecycle import fingerprint

            if db.execute(
                "SELECT 1 FROM memory_forgotten WHERE digest=ANY(%s)",
                (
                    [fingerprint(t) for t in (body.title, body.body, body.memory_meta.evidence)],
                ),
            ).fetchone():
                raise HTTPException(409, "Diese Erinnerung wurde vergessen.")
            if (
                not body.document_id
                and db.execute(
                    "SELECT 1 FROM documents WHERE kind='memory' AND NOT deleted AND (lower(btrim(title))=lower(btrim(%s)) OR body=%s)",
                    (body.title, body.body),
                ).fetchone()
            ):
                raise HTTPException(409, "Erinnerung bereits vorhanden.")
        if body.operation == "forget" and not body.document_id:
            raise HTTPException(400, "Erinnerung zuerst lesen.")
        before = {}
        if body.document_id:
            row = db.execute(
                "SELECT title,body,revision,kind,source_task,ai_allowed,confirmed FROM documents WHERE id=%s AND NOT deleted AND kind IN ('note','memory')",
                (body.document_id,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Freigegebener Eintrag nicht gefunden.")
            if not (row["ai_allowed"] if row["kind"] == "note" else row["confirmed"]):
                raise HTTPException(403, "Dieser Eintrag ist nicht für Lumen freigegeben.")
            if row["revision"] != body.document_revision:
                raise HTTPException(409, "Notiz inzwischen geändert. Aktuelle Fassung laden.")
            if body.operation == "forget" and row["kind"] != "memory":
                raise HTTPException(400, "Nur Erinnerungen können hier vergessen werden.")
            before = row
            if before["source_task"]:
                before["source_task"] = str(before["source_task"])
        elif body.document_revision:
            raise HTTPException(400, "Eine neue Erinnerung hat noch keine Revision.")
        if body.manual_review or body.related_notes or body.reason or audience_expanded:
            targets = []
            for target in dict.fromkeys(body.related_notes):
                item = db.execute("SELECT id,data_owner,title,revision FROM documents WHERE id=%s AND kind='note' AND ai_allowed AND NOT deleted", (target,)).fetchone()
                if not item or target == body.document_id:
                    raise HTTPException(409, "Verknüpfungsziel fehlt oder ist nicht freigegeben.")
                ensure_audience(db, [item["data_owner"]], task["data_owner"])
                ensure_audience(db, [item["data_owner"]], storage)
                targets.append(dict(id=str(item["id"]), title=item["title"], revision=item["revision"]))
            before["review"] = dict(reason=body.reason, manual=body.manual_review or bool(targets) or audience_expanded, targets=targets, audience_expanded=audience_expanded)
        _target_access(db, device, before)
        row = db.execute(
            """INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,memory_meta,operation)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                uuid4(),
                identity,
                task["data_owner"],
                user["id"],
                body.document_id,
                body.document_revision,
                body.title,
                body.body,
                Jsonb(before),
                Jsonb(body.memory_meta.model_dump() if body.memory_meta else {}),
                body.operation,
            ),
        ).fetchone()
        event(db, task["data_owner"], "proposal.created", {"id": str(row["id"]), "task_id": str(identity)})
    return public(row)


@router.post("/proposals/{identity}/approve")
def approve(identity: UUID, user=Depends(current_user)):
    return apply(identity, user)


def apply(identity, user, generation=None):
    with connection(user["id"]) as db:
        from .memory_lifecycle import lock

        visible = db.execute("SELECT task_id,data_owner,document_id,state,before FROM proposals WHERE id=%s", (identity,)).fetchone()
        if not visible:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        device = _task_write(db, visible['task_id'], user, generation)
        _target_access(db, device, visible['before'])
        mobile_access(db, user, visible, writing=True)
        if visible["state"] != "pending":
            raise HTTPException(409, "Vorschlag ist bereits abgeschlossen.")
        storage = write_destination(db, user, visible["document_id"])
        for boundary in sorted({str(storage), str(visible["data_owner"])}):
            lock(db, boundary)
        proposal = db.execute(
            "SELECT *,expires>now() AS valid FROM proposals WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not proposal:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        if proposal['task_id'] != visible['task_id']:
            raise HTTPException(409, 'Vorschlag inzwischen geändert. Bitte neu laden.')
        access(user, proposal["data_owner"], True)
        if proposal["state"] != "pending" or not proposal["valid"]:
            raise HTTPException(409, "Vorschlag ist abgelaufen oder bereits abgeschlossen.")
        review = proposal["before"].get("review", {})
        if generation is not None and review.get("manual"):
            return None
        try:
            ensure_audience(db, [proposal["data_owner"]], storage)
        except HTTPException as error:
            if error.status_code != 403 or generation is not None:
                raise
            if not review.get("audience_expanded"):
                raise HTTPException(409, "Der Leserkreis der Zielnotiz hat sich geändert. Bitte einen neuen Vorschlag mit Veröffentlichungshinweis prüfen.") from None
        for target in review.get("targets", []):
            if not db.execute("SELECT 1 FROM documents WHERE id=%s AND revision=%s AND kind='note' AND ai_allowed AND NOT deleted FOR SHARE", (target["id"], target["revision"])).fetchone():
                raise HTTPException(409, "Verknüpfungsziel geändert oder nicht mehr freigegeben. Bitte neu prüfen.")
            from .context import sources
            sources(db, [target["id"]], destination=storage)
        if generation is not None:
            from .service_tasks import guard

            if proposal["memory_meta"].get("automatic") and proposal["before"].get("kind", "memory") == "memory":
                from .memory_preferences import load

                settings = load(db)
                if not all(settings[key] for key in ("enabled", "learn", "automatic")):
                    return None
            else:
                row = db.execute(
                    "SELECT collection,ai_override FROM documents WHERE id=%s AND kind='note' AND ai_allowed AND NOT deleted",
                    (proposal["document_id"],),
                ).fetchone()
                rule = (
                    db.execute(
                        "SELECT edit_notes FROM knowledge_permissions WHERE data_owner=%s AND allowed IS NOT NULL AND (collection=%s OR starts_with(%s,collection||'/')) ORDER BY length(collection) DESC LIMIT 1",
                        (storage, row["collection"], row["collection"]),
                    ).fetchone()
                    if row
                    else None
                )
                if not rule or not rule["edit_notes"] or proposal["operation"] != "remember":
                    return None
            task = guard(db, proposal["task_id"], user, generation, ("completed",))
            if task.get("tool_device_id"):
                from .devices import require

                actor = dict(user, device_id=task["tool_device_id"])
                require(actor, "tasks")
                require(actor, "memory")
        if proposal["memory_meta"].get("automatic"):
            from .memory_lifecycle import fingerprint

            if db.execute(
                "SELECT 1 FROM memory_forgotten WHERE data_owner=%s AND digest=ANY(%s)",
                (
                    storage,
                    [
                        fingerprint(t)
                        for t in (
                            proposal["title"],
                            proposal["body"],
                            proposal["memory_meta"].get("evidence", ""),
                        )
                    ],
                ),
            ).fetchone():
                raise HTTPException(409, "Diese Erinnerung wurde vergessen.")
        if proposal["operation"] == "forget":
            old = db.execute(
                "SELECT * FROM documents WHERE id=%s AND data_owner=%s AND revision=%s AND kind='memory' AND confirmed AND NOT deleted FOR UPDATE",
                (proposal["document_id"], storage, proposal["document_revision"]),
            ).fetchone()
            if not old:
                raise HTTPException(409, "Erinnerung inzwischen geändert oder nicht freigegeben.")
            row = db.execute(
                "UPDATE documents SET deleted=true,body='',title='',memory_meta='{}',revision=revision+1,updated=now() WHERE id=%s RETURNING *",
                (old["id"],),
            ).fetchone()
            from .memory_lifecycle import forget

            forget(db, storage, old)
        elif proposal["document_id"]:
            row = db.execute(
                """UPDATE documents SET title=%s,body=%s,revision=revision+1,updated=now(),
                source_task=CASE WHEN kind='memory' THEN %s ELSE source_task END,
                memory_meta=CASE WHEN kind='memory' AND %s::jsonb!='{}'::jsonb THEN %s ELSE memory_meta END
                WHERE id=%s AND data_owner=%s AND revision=%s AND NOT deleted AND kind=%s
                AND ((kind='note' AND ai_allowed) OR (kind='memory' AND confirmed))
                AND (NOT %s OR memory_meta->>'automatic'='true') RETURNING *""",
                (
                    proposal["title"],
                    proposal["body"],
                    proposal["task_id"],
                    Jsonb(proposal["memory_meta"]),
                    Jsonb(proposal["memory_meta"]),
                    proposal["document_id"],
                    storage,
                    proposal["document_revision"],
                    proposal["before"].get("kind", "note"),
                    bool(proposal["memory_meta"].get("automatic")),
                ),
            ).fetchone()
            if not row:
                raise HTTPException(
                    409, "Notiz inzwischen geändert. Dieser Vorschlag kann nicht mehr angewendet werden."
                )
        else:
            row = db.execute(
                """INSERT INTO documents(id,data_owner,author_id,kind,title,body,confirmed,source_task,memory_meta)
                VALUES(%s,%s,%s,'memory',%s,%s,true,%s,%s) RETURNING *""",
                (
                    uuid4(),
                    storage,
                    user["id"],
                    proposal["title"],
                    proposal["body"],
                    proposal["task_id"],
                    Jsonb(proposal["memory_meta"]),
                ),
            ).fetchone()
        db.execute(
            "UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','applied','at',now())),state='applied',applied_by=%s,document_id=%s,applied_automatically=%s WHERE id=%s",
            (user["id"], row["id"], generation is not None, identity),
        )
        event(
            db,
            storage,
            "document.deleted" if row["deleted"] else "document.changed",
            {"id": str(row["id"]), "kind": row["kind"], "revision": row["revision"]},
        )
    return public(row)


@router.delete("/proposals/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        visible = db.execute("SELECT task_id,before FROM proposals WHERE id=%s", (identity,)).fetchone()
        if not visible:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        device = _task_write(db, visible['task_id'], user)
        _target_access(db, device, visible['before'])
        mobile_access(db, user, visible, writing=True)
        row = db.execute(
            "UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','revoked','at',now())),state='revoked' WHERE id=%s AND task_id=%s AND state='pending' RETURNING data_owner",
            (identity, visible['task_id']),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Vorschlag bereits abgeschlossen oder nicht freigegeben.")
        event(db, row["data_owner"], "proposal.revoked", {"id": str(identity)})
    return {"ok": True}


@router.post("/proposals/{identity}/undo")
def undo(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        from .memory_lifecycle import lock

        visible = db.execute("SELECT task_id,data_owner,document_id,before FROM proposals WHERE id=%s", (identity,)).fetchone()
        if not visible:
            raise HTTPException(404, "Vorschlag nicht gefunden.")
        device = _task_write(db, visible['task_id'], user, recovery=True)
        _target_access(db, device, visible['before'])
        mobile_access(db, user, visible, writing=True)
        storage = write_destination(db, user, visible["document_id"])
        for boundary in sorted({str(storage), str(visible["data_owner"])}):
            lock(db, boundary)
        access(user, visible["data_owner"], True)
        proposal = db.execute("SELECT * FROM proposals WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not proposal or proposal['task_id'] != visible['task_id']:
            raise HTTPException(409, 'Vorschlag inzwischen geändert. Bitte neu laden.')
        if proposal["state"] != "applied" or proposal["before"].get("kind") != "note":
            raise HTTPException(409, "Nur übernommene Notizänderungen können hier rückgängig gemacht werden.")
        row = db.execute(
            """UPDATE documents SET title=%s,body=%s,revision=revision+1,updated=now()
            WHERE id=%s AND data_owner=%s AND kind='note' AND NOT deleted AND revision=%s RETURNING *""",
            (
                proposal["before"]["title"],
                proposal["before"]["body"],
                proposal["document_id"],
                storage,
                proposal["document_revision"] + 1,
            ),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Notiz inzwischen geändert. Die neuere Fassung bleibt erhalten.")
        db.execute("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','undone','at',now())),state='undone' WHERE id=%s", (identity,))
        event(
            db,
            storage,
            "document.changed",
            {"id": str(row["id"]), "kind": "note", "revision": row["revision"]},
        )
    return public(row)


def finish(task):
    """Apply only after all model/source checks succeeded; conflicts remain inspectable proposals."""
    user = dict(id=task["actor_id"])
    with connection(user["id"]) as db:
        pending = db.execute(
            "SELECT id FROM proposals WHERE task_id=%s AND state='pending' AND before->>'kind'='note' ORDER BY created LIMIT 10",
            (task["id"],),
        ).fetchall()
    for item in pending:
        try:
            apply(item["id"], user, generation=task["generation"])
        except HTTPException:
            pass  # A revoked grant, stale note or changed task retains its manual preview.


@router.get('/documents/{identity}/connections')
def connections(identity: UUID, user=Depends(current_user)):
    """Resolve explicit Markdown note references, including synced relative notebook paths."""
    import re
    import posixpath
    from urllib.parse import unquote, urlsplit, parse_qs
    from .content import get_document

    source = get_document(identity, user)
    paths, ids = [], []
    for raw in re.findall(r'(?<!!)\[[^\]\n]*\]\(([^)\n]+)\)', source['body'])[:100]:
        try:
            url = urlsplit(raw)
        except ValueError:
            continue
        if url.scheme or url.netloc:
            continue
        target = parse_qs(url.query).get('document', [''])[0]
        try:
            ids.append(UUID(target))
        except ValueError:
            if not source.get('note_path') or not url.path or url.path.startswith('/'):
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(source['note_path']), unquote(url.path)))
            if not path.startswith('../') and path.endswith('.md'):
                paths.append(path)
    with connection(user['id']) as db:
        return db.execute("SELECT id,title,revision FROM documents WHERE data_owner=%s AND kind='note' AND NOT deleted AND (id=ANY(%s::uuid[]) OR note_path=ANY(%s::text[])) ORDER BY title,id LIMIT 100", (source['data_owner'], ids, paths)).fetchall()
