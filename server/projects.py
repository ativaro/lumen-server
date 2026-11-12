"""Project planning belongs to collections; resources retain their own permissions."""

from typing import Literal
from datetime import date
from uuid import UUID
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from psycopg.types.json import Jsonb
from .content import personal_owner
from .context import ContextRef, prepare, validate
from .jobs import NewTask, submit
from .project_collections import project as collection, changed, visible_item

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
