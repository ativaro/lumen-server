"""Projects reuse workspaces, their membership boundary and existing app resources."""

from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, documents, event
from .context import ContextRef, prepare
from .db import connection
from .files import files
from .jobs import NewTask, submit, tasks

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


def photo_material(db, ref, workspace):
    # Project membership never grants access to another workspace's photos.
    row = db.execute(
        "SELECT name,version FROM files WHERE id=%s AND workspace_id=%s "
        "AND purpose='user' AND current AND NOT trashed AND mime IN ('image/jpeg','image/png')",
        (ref["id"], workspace),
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


def locked_items(db, workspace):
    # serialize changes per project; split locks if large shared projects need it.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("project:" + str(workspace),))
    return {
        r["id"]: r
        for r in db.execute("SELECT * FROM project_items WHERE workspace_id=%s", (workspace,)).fetchall()
    }


def root(db, workspace, items):
    if workspace not in items:
        items[workspace] = db.execute(
            """INSERT INTO project_items(id,workspace_id,kind,title,revision)
            SELECT id,id,'project',title,0 FROM workspaces WHERE id=%s RETURNING *""",
            (workspace,),
        ).fetchone()
    return items[workspace]


def item_in(items, identity):
    item = items.get(identity)
    if not item:
        raise HTTPException(404, "Projekteintrag nicht gefunden.")
    return item


def active(item, items):
    if (
        item["archived"]
        or items.get(item["workspace_id"], {}).get("archived")
        or (item["parent_id"] and items[item["parent_id"]]["archived"])
    ):
        raise HTTPException(409, "Eintrag oder Vorhaben ist archiviert.")


def revision(item, value):
    if item["revision"] != value:
        raise HTTPException(
            409, "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen."
        )


def latest_runs(db, workspace):
    return {
        r["item_id"]: r
        for r in db.execute(
            """SELECT DISTINCT ON (r.item_id) r.item_id,t.id,t.state
        FROM project_runs r JOIN tasks t ON t.id=r.task_id
        WHERE r.workspace_id=%s ORDER BY r.item_id,t.created DESC,t.id DESC""",
            (workspace,),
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


@router.get("/{workspace}")
def overview(workspace: UUID, user=Depends(current_user)):
    role = access(user, workspace)
    with connection(user["id"]) as db:
        items = db.execute(
            "SELECT * FROM project_items WHERE workspace_id=%s ORDER BY created,id", (workspace,)
        ).fetchall()
        project = next((item for item in items if item["kind"] == "project"), None)
        if not project:
            project = dict(
                id=workspace,
                workspace_id=workspace,
                parent_id=None,
                kind="project",
                title=db.execute("SELECT title FROM workspaces WHERE id=%s", (workspace,)).fetchone()[
                    "title"
                ],
                notes="",
                goal="",
                attachments=[],
                depends=[],
                done=False,
                archived=False,
                revision=0,
            )
        runs = latest_runs(db, workspace)
        automations = {
            r["project_item_id"]: r
            for r in db.execute(
                "SELECT project_item_id,enabled,next_run,revision,user_id,project_error FROM routines WHERE workspace_id=%s AND project_item_id IS NOT NULL",
                (workspace,),
            ).fetchall()
        }
        for item in items:
            if item["kind"] == "automation":
                item["automation"] = automations.get(item["id"])
            item["state"] = "completed" if item["done"] else runs.get(item["id"], {}).get("state", "open")
    return {
        "workspace_id": workspace,
        "role": role,
        "notes": documents(workspace, kind="note", q="", user=user),
        "files": files(workspace, name=None, user=user),
        "tasks": tasks(workspace, user),
        "project": project,
        "items": [item for item in items if item["kind"] != "project"],
    }


@router.post("/{workspace}/items")
def create_item(workspace: UUID, body: CreateItem, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        items = locked_items(db, workspace)
        root(db, workspace, items)
        if body.id in items:
            saved = items[body.id]
            if all(saved[k] == v for k, v in body.model_dump().items()):
                return saved
            raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
        if len(items) >= 1000:
            raise HTTPException(409, "Dieses Projekt hat das Limit von 1000 Einträgen erreicht.")
        parent = item_in(items, body.parent_id)
        active(parent, items)
        if parent["kind"] != ("project" if body.kind == "initiative" else "initiative"):
            raise HTTPException(400, "Aufgaben gehören in ein Vorhaben; Vorhaben gehören in ein Projekt.")
        row = db.execute(
            """INSERT INTO project_items(id,workspace_id,parent_id,kind,title)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *""",
            (body.id, workspace, body.parent_id, body.kind, body.title),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
        event(db, workspace, "project.changed", {"id": str(body.id)})
        return row


@router.put("/{workspace}/items/{identity}")
def edit_item(workspace: UUID, identity: UUID, body: EditItem, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        items = locked_items(db, workspace)
        if identity == workspace:
            root(db, workspace, items)
        item = item_in(items, identity)
        revision(item, body.revision)
        active(item, items)
        runs = latest_runs(db, workspace)
        idle(identity, runs)
        if item["kind"] in ("project", "initiative") and (body.depends or body.done):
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
            text_refs = [ref for ref in body.attachments if ref.kind != "photo"]
            prepared = iter(prepare(db, text_refs, workspace))
            attachments = [
                photo_material(db, ref, workspace)
                if ref["kind"] == "photo"
                else next(prepared)
                for ref in refs
            ]
            attachments = [{k: v for k, v in ref.items() if k != "text"} for ref in attachments]
        if item["kind"] == "project":
            if len(body.title) > 80:
                raise HTTPException(422, "Projektname ist auf 80 Zeichen begrenzt.")
            db.execute("UPDATE workspaces SET title=%s WHERE id=%s", (body.title, workspace))
        row = db.execute(
            """UPDATE project_items SET title=%s,notes=%s,goal=%s,attachments=%s,depends=%s,
            done=%s,operation=%s,interval_minutes=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *""",
            (
                body.title,
                body.notes,
                body.goal,
                Jsonb(attachments),
                depends,
                body.done,
                body.operation,
                body.interval_minutes,
                identity,
            ),
        ).fetchone()
        from .project_automation import pause_related

        pause_related(db, workspace, identity)
        event(db, workspace, "project.changed", {"id": str(identity)})
        return row


@router.patch("/{workspace}/items/{identity}/archive")
def archive_item(workspace: UUID, identity: UUID, body: ArchiveItem, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        items = locked_items(db, workspace)
        if identity == workspace:
            root(db, workspace, items)
        item = item_in(items, identity)
        revision(item, body.revision)
        if not body.archived and item["parent_id"] and items[item["parent_id"]]["archived"]:
            raise HTTPException(409, "Zuerst das Vorhaben wiederherstellen.")
        runs = latest_runs(db, workspace)
        for child in items.values():
            if identity == workspace or child["id"] == identity or child["parent_id"] == identity:
                idle(child["id"], runs)
        row = db.execute(
            "UPDATE project_items SET archived=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
            (body.archived, identity),
        ).fetchone()
        from .project_automation import pause_related

        pause_related(db, workspace, identity)
        event(db, workspace, "project.changed", {"id": str(identity)})
        return row


@router.get("/{workspace}/items/{identity}/runs")
def item_runs(workspace: UUID, identity: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        if not db.execute(
            "SELECT 1 FROM project_items WHERE id=%s AND workspace_id=%s", (identity, workspace)
        ).fetchone():
            raise HTTPException(404, "Projekteintrag nicht gefunden.")
        return db.execute(
            """SELECT t.*,r.snapshot FROM project_runs r JOIN tasks t ON t.id=r.task_id
            WHERE r.workspace_id=%s AND r.item_id=%s ORDER BY t.created DESC,t.id DESC""",
            (workspace, identity),
        ).fetchall()


@router.post("/{workspace}/items/{identity}/runs")
def start_item(workspace: UUID, identity: UUID, body: StartItem, user=Depends(current_user)):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        return start_run(db, workspace, identity, body, user)


def start_run(db, workspace, identity, body, user):
    items = locked_items(db, workspace)
    item = item_in(items, identity)
    replay = db.execute(
        """SELECT r.item_id,r.snapshot,t.* FROM project_runs r JOIN tasks t ON t.id=r.task_id
        WHERE r.workspace_id=%s AND r.request_id=%s""",
        (workspace, body.request_id),
    ).fetchone()
    if replay:
        if (
            replay["item_id"] != identity
            or replay["actor_id"] != user["id"]
            or replay["snapshot"][-1]["revision"] != body.revision
        ):
            raise HTTPException(409, "Auftrags-ID wurde bereits anders verwendet.")
        return replay
    revision(item, body.revision)
    active(item, items)
    if item["kind"] not in ("analysis", "research", "automation"):
        raise HTTPException(400, "Diese Aufgabe wird manuell erledigt.")
    if not item["goal"].strip():
        raise HTTPException(400, "Bitte zuerst das gewünschte Ergebnis beschreiben.")
    runs = latest_runs(db, workspace)
    idle(identity, runs)
    check_dependencies(item, items, runs)
    prompt, attachments, snapshot = run_context(db, workspace, item, items)
    task = submit(
        NewTask(
            workspace_id=workspace,
            prompt=prompt,
            attachments=attachments,
            idempotency_key="project:" + str(body.request_id),
        ),
        user,
        transaction=db,
    )
    db.execute(
        "INSERT INTO project_runs(task_id,workspace_id,item_id,request_id,snapshot) VALUES(%s,%s,%s,%s,%s)",
        (task["id"], workspace, identity, body.request_id, Jsonb(snapshot)),
    )
    return task


def run_context(db, workspace, item, items):
    levels = [items[workspace], items[item["parent_id"]], item]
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
            photo_material(db, ref, workspace)
    attachments = [ContextRef(**ref) for ref in material.values() if ref["kind"] != "photo"]
    snapshot = [
        {"id": str(level["id"]), "title": level["title"], "revision": level["revision"]} for level in levels
    ]
    return prompt, attachments, snapshot


@router.put("/{workspace}/items/{identity}/automation")
def configure_automation(workspace: UUID, identity: UUID, body: AutomationConfig, user=Depends(current_user)):
    from .project_automation import configure

    return configure(workspace, identity, body, user)
