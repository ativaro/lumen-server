"""Paired project clients use the same project operations as the web UI."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from . import projects, content, jobs, task_control
from .content import Space, access
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/projects")


def authorized(user, workspace=None, write=False):
    require(user, "projects")
    if workspace is not None:
        return access(user, workspace, write)


@router.get("")
def listing(user=Depends(device_user)):
    authorized(user)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT w.id,w.title,w.private,w.owner_id=%s AS owned,lumen_role(w.id) AS role FROM workspaces w ORDER BY w.created,w.id",
            (user["id"],),
        ).fetchall()


@router.post("/{workspace}")
def create(workspace: UUID, body: Space, user=Depends(device_user)):
    authorized(user)
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("project:" + str(workspace),))
        old = db.execute("SELECT * FROM workspaces WHERE id=%s", (workspace,)).fetchone()
        if old:
            if old["owner_id"] != user["id"] or old["private"]:
                raise HTTPException(409, "Projektkennung ist nicht verfügbar.")
            return {"id": old["id"], "title": old["title"], "role": "manager"}
        # private=true denotes the SINGLE account inbox in existing pairing joins.
        # A new project is unshared: only its owner receives membership.
        db.execute(
            "INSERT INTO workspaces(id,title,owner_id,private) VALUES(%s,%s,%s,false)",
            (workspace, body.title, user["id"]),
        )
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')", (workspace, user["id"]))
    return {"id": workspace, "title": body.title, "role": "manager"}


@router.get("/{workspace}")
def snapshot(workspace: UUID, user=Depends(device_user)):
    role = authorized(user, workspace)
    data = projects.overview(workspace, user)
    return {"workspace_id": workspace, "role": role, "project": data["project"], "items": data["items"]}


@router.post("/{workspace}/items")
def create_item(workspace: UUID, body: projects.CreateItem, user=Depends(device_user)):
    authorized(user, workspace, True)
    return projects.create_item(workspace, body, user)


@router.post("/{workspace}/items/{identity}")
def edit(workspace: UUID, identity: UUID, body: projects.EditItem, user=Depends(device_user)):
    authorized(user, workspace, True)
    data = snapshot(workspace, user)
    row = next((r for r in [data["project"], *data["items"]] if r["id"] == identity), None)
    if row and row["revision"] > body.revision:
        expected = body.model_dump(mode="json", exclude={"revision"})
        current = {k: row.get(k, default) for k, default in expected.items()}
        current["depends"] = [str(value) for value in row["depends"]]
        current["attachments"] = [
            {k: str(r[k]) if k == "id" else r[k] for k in ("id", "kind", "revision", "mode")}
            for r in row["attachments"]
        ]
        if current == expected:
            return row
    return projects.edit_item(workspace, identity, body, user)


@router.post("/{workspace}/items/{identity}/archive")
def archive(workspace: UUID, identity: UUID, body: projects.ArchiveItem, user=Depends(device_user)):
    authorized(user, workspace, True)
    data = snapshot(workspace, user)
    row = next((r for r in [data["project"], *data["items"]] if r["id"] == identity), None)
    if row and row["archived"] == body.archived:
        return row
    return projects.archive_item(workspace, identity, body, user)


@router.get("/{workspace}/activity")
def activity(workspace: UUID, user=Depends(device_user)):
    """Native workspaces see existing results, with separate content capabilities."""
    authorized(user, workspace)
    require(user, "tasks")
    data = projects.overview(workspace, user)
    # Project material references already exist in items. Content stays behind its grant.
    for capability, key in (("notes", "notes"), ("drive", "files")):
        if capability not in user["capabilities"]:
            data[key] = []
        else:
            require(user, capability)
            data[key] = [
                {k: row[k] for k in ("id", "title", "name", "revision") if k in row} for row in data[key]
            ]
    data["members"] = content.members(workspace, user)
    return data


@router.get("/{workspace}/items/{identity}/runs")
def runs(workspace: UUID, identity: UUID, user=Depends(device_user)):
    authorized(user, workspace)
    require(user, "tasks")
    return projects.item_runs(workspace, identity, user)


@router.post("/{workspace}/items/{identity}/runs")
def start(workspace: UUID, identity: UUID, body: projects.StartItem, user=Depends(device_user)):
    authorized(user, workspace, True)
    require(user, "tasks")
    return projects.start_item(workspace, identity, body, user)


@router.post("/{workspace}/items/{identity}/automation")
def automation(workspace: UUID, identity: UUID, body: projects.AutomationConfig, user=Depends(device_user)):
    authorized(user, workspace, True)
    require(user, "tasks")
    return projects.configure_automation(workspace, identity, body, user)


def task_in(workspace, identity, user):
    authorized(user, workspace, True)
    require(user, "tasks")
    if jobs.get_task(identity, user)["workspace_id"] != workspace:
        raise HTTPException(404, "Auftrag gehört nicht zu diesem Projekt.")


@router.post("/{workspace}/tasks/{identity}/cancel")
def cancel(workspace: UUID, identity: UUID, user=Depends(device_user)):
    task_in(workspace, identity, user)
    return jobs.cancel_task(identity, user)


@router.post("/{workspace}/tasks/{identity}/rerun")
def rerun(workspace: UUID, identity: UUID, body: task_control.Rerun, user=Depends(device_user)):
    task_in(workspace, identity, user)
    return task_control.rerun(identity, body, user)
