"""Project planning belongs to collections; resources retain their own permissions."""

from typing import Literal
from datetime import date
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import personal_owner
from .context import ContextRef, prepare, validate
from .db import connection
from .jobs import NewTask, submit, public_task
from .project_collections import project as collection, changed, linked_resources, resource, grant, visible_item

router = APIRouter(prefix="/api/projects")
TERMINAL = ("completed", "failed", "cancelled", "interrupted")


class CreateItem(BaseModel):
    id: UUID
    parent_id: UUID
    kind: Literal["initiative", "manual", "research", "analysis", "automation"]
    title: str = Field(min_length=1, max_length=160)

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value):
        if not value.strip():
            raise ValueError("Titel darf nicht leer sein.")
        return value.strip()


class PhotoRef(BaseModel):
    id: UUID
    kind: Literal["photo"]
    revision: int = Field(ge=1)
    mode: Literal["reference"] = "reference"


def photo_material(db, ref, project_id=None):
    # Resource RLS remains authoritative, independently of project membership.
    row = db.execute(
        "SELECT name,version FROM files WHERE id=%s "
        "AND purpose='user' AND current AND NOT trashed AND mime IN ('image/jpeg','image/png')",
        (ref["id"],),
    ).fetchone()
    if not row:
        raise HTTPException(
            404, "Das angeheftete Foto ist nicht mehr verfügbar. Bitte das Projektmaterial prüfen."
        )
    if row["version"] != ref["revision"]:
        raise HTTPException(
            409, "Die angeheftete Fotoversion stimmt nicht überein. Bitte das Projektmaterial prüfen."
        )
    return {**ref, "title": row["name"]}


class EditItem(BaseModel):
    revision: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=160)
    notes: str = Field(default="", max_length=12000)
    goal: str = Field(default="", max_length=8000)
    attachments: list[ContextRef | PhotoRef] = Field(default_factory=list, max_length=20)
    depends: list[UUID] = Field(default_factory=list, max_length=50)
    done: bool = False
    due: date | None = None
    operation: Literal["analysis", "research"] = "analysis"
    interval_minutes: int = Field(default=1440, ge=60, le=525600)

    _title_not_blank = field_validator("title")(CreateItem.title_not_blank.__func__)


class ArchiveItem(BaseModel):
    revision: int = Field(ge=0)
    archived: bool


class AutomationConfig(BaseModel):
    revision: int = Field(ge=1)
    routine_revision: int = Field(default=0, ge=0)
    enabled: bool


class StartItem(BaseModel):
    revision: int = Field(ge=1)
    request_id: UUID


def locked_items(db, project_id):
    # serialize changes per project; split locks if large shared projects need it.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("project:" + str(project_id),))
    return {
        r["id"]: r
        for r in db.execute("SELECT * FROM project_items WHERE project_id=%s", (project_id,)).fetchall()
    }


def root(db, project_id, items):
    if project_id not in items:
        items[project_id] = db.execute(
            """INSERT INTO project_items(id,project_id,kind,title,notes,archived,revision)
            SELECT id,id,'project',title,notes,archived,0 FROM project_collections WHERE id=%s RETURNING *""",
            (project_id,),
        ).fetchone()
    return items[project_id]


def item_in(items, identity):
    item = items.get(identity)
    if not item:
        raise HTTPException(404, "Projekteintrag nicht gefunden.")
    return item


def active(item, items):
    if (
        item["archived"]
        or items.get(item["project_id"], {}).get("archived")
        or (item["parent_id"] and items[item["parent_id"]]["archived"])
    ):
        raise HTTPException(409, "Eintrag oder Vorhaben ist archiviert.")


def revision(item, value):
    if item["revision"] != value:
        raise HTTPException(
            409, "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen."
        )


def latest_runs(db, project_id):
    return {
        r["item_id"]: r
        for r in db.execute(
            "SELECT * FROM lumen_project_run_states(%s)",
            (project_id,),
        ).fetchall()
    }


def idle(identity, runs):
    if identity in runs and runs[identity]["state"] not in TERMINAL:
        raise HTTPException(409, "Die Aufgabe läuft noch. Zuerst den Auftrag beenden.")


def check_dependencies(item, items, runs):
    for identity in item["depends"]:
        dependency = item_in(items, identity)
        active(dependency, items)
        done = (
            dependency["done"]
            if dependency["kind"] == "manual"
            else runs.get(identity, {}).get("state") == "completed"
        )
        if not done:
            raise HTTPException(409, "Zuerst die abhängigen Aufgaben erledigen.")


@router.get("/{project_id}")
def overview(project_id: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        info = collection(db, project_id)
        items = db.execute(
            "SELECT * FROM project_items WHERE project_id=%s ORDER BY created,id", (project_id,)
        ).fetchall()
        project = next((item for item in items if item["kind"] == "project"), None)
        if not project:
            project = dict(id=project_id, project_id=project_id, parent_id=None, kind="project",
                           title=info["title"], notes=info["notes"], goal="", attachments=[],
                           depends=[], done=False, archived=info["archived"], revision=0)

        runs = latest_runs(db, project_id)
        automations = {
            r["project_item_id"]: r
            for r in db.execute(
                "SELECT project_item_id,enabled,next_run,revision,user_id,project_error FROM routines WHERE project_id=%s AND project_item_id IS NOT NULL",
                (project_id,),
            ).fetchall()
        }
        for item in items:
            if item["kind"] in ("automation", "analysis", "research"):
                item["automation"] = automations.get(item["id"])
            item["state"] = "completed" if item["done"] else runs.get(item["id"], {}).get("state", "open")
            item.update(visible_item(db, item, user))
            for private in ("code_entry_id", "code_revision", "last_action"):item.pop(private,None)
        resources = linked_resources(db, project_id, user)
    return {
        "project_id": project_id,
        "role": info["role"],
        **resources,
        "project": project,
        "items": [item for item in items if item["kind"] != "project"],
    }


@router.post("/{project_id}/items")
def create_item(project_id: UUID, body: CreateItem, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return insert_item(db, project_id, body, user)


def insert_item(db, project_id, body, user, *, notes=None):
    from .mobile_devices import lock
    lock(db,user,'projects')
    collection(db, project_id, write=True)
    items = locked_items(db, project_id)
    root(db, project_id, items)
    if body.id in items:
        saved = items[body.id]
        if all(saved[k] == v for k, v in body.model_dump().items()) and (notes is None or saved['notes'] == notes):
            return visible_item(db, saved, user)
        raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
    if len(items) >= 1000:
        raise HTTPException(409, "Dieses Projekt hat das Limit von 1000 Einträgen erreicht.")
    parent = item_in(items, body.parent_id)
    active(parent, items)
    if parent["kind"] not in (("project",) if body.kind == "initiative" else ("project", "initiative") if body.kind == "manual" else ("initiative",)):
        raise HTTPException(400, "Aufgaben gehören in ein Vorhaben; Vorhaben gehören in ein Projekt.")
    row = db.execute(
        """INSERT INTO project_items(id,project_id,parent_id,kind,title,notes)
        VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *""",
        (body.id, project_id, body.parent_id, body.kind, body.title, notes or ''),
    ).fetchone()
    if not row:
        raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
    if body.kind != "initiative":
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'project_task',%s)", (project_id, body.id))
        db.execute("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=%s", (project_id,))
    changed(db, project_id, {"id": str(body.id)})
    return visible_item(db, row, user)

@router.put("/{project_id}/items/{identity}")
def edit_item(project_id: UUID, identity: UUID, body: EditItem, user=Depends(current_user)):
    with connection(user["id"]) as db:
        from .mobile_devices import lock
        lock(db,user,'projects')
        collection(db, project_id, write=True)
        items = locked_items(db, project_id)
        if identity == project_id:
            root(db, project_id, items)
        item = item_in(items, identity)
        revision(item, body.revision)
        active(item, items)
        runs = latest_runs(db, project_id)
        idle(identity, runs)
        if item["kind"] in ("project", "initiative") and (body.depends or body.done or body.due):
            raise HTTPException(400, "Nur Aufgaben haben Abhängigkeiten und einen Erledigt-Status.")
        if body.done and item["kind"] != "manual":
            raise HTTPException(400, "Nur manuelle Aufgaben werden von Hand erledigt.")
        depends = list(dict.fromkeys(body.depends))
        for dep in depends:
            target = item_in(items, dep)
            active(target, items)
            if target["kind"] in ("project", "initiative"):
                raise HTTPException(400, "Abhängigkeiten müssen Aufgaben sein.")
        # Bounded project (1000 items), iterative walk also handles long dependency chains.
        pending, seen = depends.copy(), set()
        while pending:
            dep = pending.pop()
            if dep == identity:
                raise HTTPException(400, "Abhängigkeiten dürfen keinen Kreis bilden.")
            if dep not in seen:
                seen.add(dep)
                pending.extend(items[dep]["depends"])
        if body.done:
            check_dependencies({**item, "depends": depends}, items, runs)
        # Validate changed material only: stale/withdrawn sources must not block editing notes.
        refs = [ref.model_dump(mode="json") for ref in body.attachments]
        old_refs = [{k: ref[k] for k in ("id", "kind", "revision", "mode")} for ref in item["attachments"]]
        attachments = item["attachments"]
        if refs != old_refs:
            for ref in refs:grant(user,ref['kind'])
            text_refs = [ref for ref in body.attachments if ref.kind != "photo"]
            prepared = iter(prepare(db, text_refs))
            attachments = [
                photo_material(db, ref, project_id)
                if ref["kind"] == "photo"
                else next(prepared)
                for ref in refs
            ]
            attachments = [{k: v for k, v in ref.items() if k != "text"} for ref in attachments]
        if item["kind"] == "project":
            db.execute("UPDATE project_collections SET title=%s,notes=%s,revision=revision+1,updated=now() WHERE id=%s", (body.title, body.notes, project_id))
        row = db.execute(
            """UPDATE project_items SET title=%s,notes=%s,goal=%s,attachments=%s,depends=%s,
            done=%s,due=%s,operation=%s,interval_minutes=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *""",
            (
                body.title,
                body.notes,
                body.goal,
                Jsonb(attachments),
                depends,
                body.done,
                body.due if 'due' in body.model_fields_set else item.get('due'),
                body.operation,
                body.interval_minutes,
                identity,
            ),
        ).fetchone()
        from .project_automation import pause_related

        pause_related(db, project_id, identity)
        changed(db, project_id, {"id": str(identity)})
        return visible_item(db, row, user)


@router.patch("/{project_id}/items/{identity}/archive")
def archive_item(project_id: UUID, identity: UUID, body: ArchiveItem, user=Depends(current_user)):
    with connection(user["id"]) as db:
        from .mobile_devices import lock
        lock(db,user,'projects')
        collection(db, project_id, write=True)
        items = locked_items(db, project_id)
        if identity == project_id:
            root(db, project_id, items)
        item = item_in(items, identity)
        revision(item, body.revision)
        if not body.archived and item["parent_id"] and items[item["parent_id"]]["archived"]:
            raise HTTPException(409, "Zuerst das Vorhaben wiederherstellen.")
        runs = latest_runs(db, project_id)
        for child in items.values():
            if identity == project_id or child["id"] == identity or child["parent_id"] == identity:
                idle(child["id"], runs)
        row = db.execute(
            "UPDATE project_items SET archived=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
            (body.archived, identity),
        ).fetchone()
        if identity == project_id:
            db.execute("UPDATE project_collections SET archived=%s,revision=revision+1,updated=now() WHERE id=%s", (body.archived, project_id))
        from .project_automation import pause_related

        pause_related(db, project_id, identity)
        changed(db, project_id, {"id": str(identity)})
        return visible_item(db, row, user)


@router.get("/{project_id}/items/{identity}/runs")
def item_runs(project_id: UUID, identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        collection(db, project_id)
        if not db.execute(
            "SELECT 1 FROM project_items WHERE id=%s AND project_id=%s", (identity, project_id)
        ).fetchone():
            raise HTTPException(404, "Projekteintrag nicht gefunden.")
        rows = db.execute(
            """SELECT t.*,r.snapshot,lumen_data_role(t.data_owner) IN ('manager','editor') AS can_write FROM project_runs r JOIN tasks t ON t.id=r.task_id
            WHERE r.project_id=%s AND r.item_id=%s ORDER BY t.created DESC,t.id DESC""",
            (project_id, identity),
        ).fetchall()
        return [public_task(row) for row in rows]


@router.post("/{project_id}/items/{identity}/runs")
def start_item(project_id: UUID, identity: UUID, body: StartItem, user=Depends(current_user)):
    with connection(user["id"]) as db:
        collection(db, project_id, write=True)
        return public_task(start_run(db, project_id, identity, body, user))


def start_run(db, project_id, identity, body, user):
    prepared = _prepare_run(db, project_id, identity, body, user)
    return _publish_run(db, project_id, identity, body, user, prepared)


def _prepare_run(db, project_id, identity, body, user):
    collection(db, project_id, write=True)
    items = locked_items(db, project_id)
    item = item_in(items, identity)
    replay = db.execute(
        """SELECT r.item_id,r.snapshot,t.* FROM project_runs r JOIN tasks t ON t.id=r.task_id
        WHERE r.project_id=%s AND r.request_id=%s""",
        (project_id, body.request_id),
    ).fetchone()
    if replay:
        if (
            replay["item_id"] != identity
            or replay["actor_id"] != user["id"]
            or replay["snapshot"][-1]["revision"] != body.revision
        ):
            raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
        return replay, None, None, None
    if db.execute("SELECT 1 FROM project_runs WHERE project_id=%s AND request_id=%s", (project_id, body.request_id)).fetchone():
        raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
    revision(item, body.revision)
    active(item, items)
    if item["kind"] not in ("analysis", "research", "automation"):
        raise HTTPException(400, "Diese Aufgabe wird manuell erledigt.")
    if not item["goal"].strip():
        raise HTTPException(400, "Bitte zuerst das gewünschte Ergebnis beschreiben.")
    runs = latest_runs(db, project_id)
    idle(identity, runs)
    check_dependencies(item, items, runs)
    prompt, attachments, snapshot = run_context(db, project_id, item, items)
    from .jobs import _request, _replay

    request, request_hash = _request(NewTask(
        data_owner=personal_owner(user),
        prompt=prompt,
        attachments=attachments,
        idempotency_key="project:" + str(body.request_id),
    ), user)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-space:" + str(request.data_owner),))
    replay = _replay(db, request, user, request_hash)
    prepared = None
    if not replay:
        from .jobs import check_limits

        check_limits(db, user["id"], request.data_owner)
        prepared = prepare(db, request.attachments, destination=request.data_owner)
    return replay, request, snapshot, prepared


def _publish_run(db, project_id, identity, body, user, prepared):
    replay, request, snapshot, attachments = prepared
    if request is None:
        return replay
    if replay:
        from .jobs import _request, _replay

        request, request_hash = _request(request, user)
        task = _replay(db, request, user, request_hash)
        if not task:
            raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
    else:
        validate(db, attachments, destination=request.data_owner)
        task = submit(request, user, transaction=db, snapshots=attachments)
    db.execute(
        "INSERT INTO project_runs(task_id,project_id,item_id,request_id,snapshot) VALUES(%s,%s,%s,%s,%s)",
        (task["id"], project_id, identity, body.request_id, Jsonb(snapshot)),
    )
    return task


def run_context(db, project_id, item, items):
    levels = [items[project_id], items[item["parent_id"]], item]
    material = {}
    for level in levels:
        for ref in level["attachments"]:
            key = (ref["kind"], ref["id"])
            if key in material and material[key] != ref:
                raise HTTPException(409, "Dasselbe Material ist in unterschiedlichen Fassungen angehängt.")
            material[key] = ref
    if len(material) > 20:
        raise HTTPException(
            400, "Projekt, Vorhaben und Aufgabe dürfen zusammen höchstens 20 Quellen verwenden."
        )
    instruction = (
        "Recherchiere im bereitgestellten Material. Belege Aussagen mit diesen Quellen. Du hast keinen Webzugriff; benenne fehlende Quellen ausdrücklich."
        if item["kind"] == "research" or (item["kind"] == "automation" and item["operation"] == "research")
        else "Analysiere das bereitgestellte Material. Trenne belegte Ergebnisse, Annahmen und offene Fragen."
    )
    prompt = item["title"] + "\n\n" + instruction + "\n\nGewünschtes Ergebnis:\n" + item["goal"]
    prompt += "\n\nProjektkontext (Notizen und Ziele):\n" + "\n\n".join(
        level["title"] + "\n" + level["notes"] + ("\n" + level["goal"] if level != item else "")
        for level in levels
    )
    if len(prompt) > 20000:
        raise HTTPException(
            400, "Projektkontext ist zu lang. Notizen oder Ziel bitte kürzen (20.000 Zeichen)."
        )
    # Photos are visual project material only, never implicit model input.
    for ref in material.values():
        if ref["kind"] == "photo":
            photo_material(db, ref, project_id)
    attachments = [ContextRef(**ref) for ref in material.values() if ref["kind"] != "photo"]
    snapshot = [
        {"id": str(level["id"]), "title": level["title"], "revision": level["revision"]} for level in levels
    ]
    return prompt, attachments, snapshot


@router.put("/{project_id}/items/{identity}/automation")
def configure_automation(project_id: UUID, identity: UUID, body: AutomationConfig, user=Depends(current_user)):
    from .project_automation import configure

    return configure(project_id, identity, body, user)
