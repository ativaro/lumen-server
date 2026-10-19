"""Paired project clients use the same project operations as the web UI."""

from uuid import UUID
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from . import projects, project_collections as collections, jobs, task_control
from pydantic import BaseModel, Field
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/projects")
LegacyKind = Literal['file','note','conversation','task','project_task']
LEGACY_KINDS = ['file','note','conversation','task','project_task']


class CreateProject(BaseModel):
    title: str = Field(min_length=1, max_length=160)


def authorized(user, project_id=None, write=False):
    require(user, "projects")
    if project_id is not None:
        with connection(user["id"]) as db:
            return collections.project(db, project_id, write)["role"]


@router.get("")
def listing(offset: int = Query(0, ge=0, le=5000), user=Depends(device_user)):
    authorized(user)
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT id,title,owner_id=%s AS owned,lumen_collection_role(id) AS role FROM project_collections ORDER BY created,id LIMIT 101 OFFSET %s",
            (user["id"], offset),
        ).fetchall()
    return dict(items=rows[:100], next_offset=offset + 100 if len(rows) > 100 else None)


@router.post("/{project_id}")
def create(project_id: UUID, body: CreateProject, user=Depends(device_user)):
    authorized(user)
    return collections.create(collections.Create(id=project_id, title=body.title), user)


@router.get("/{project_id}")
def snapshot(project_id: UUID, user=Depends(device_user)):
    role = authorized(user, project_id)
    data = projects.overview(project_id, user)
    with connection(user['id']) as db:
        collection = collections.project(db, project_id)
        links = db.execute('SELECT kind,resource_id FROM project_collection_links WHERE project_id=%s AND kind=ANY(%s) ORDER BY kind,resource_id', (project_id,LEGACY_KINDS)).fetchall()
    return dict(project_id=project_id, role=role, project=data['project'], items=data['items'],
                links=links, collection_revision=collection['revision'])


class Reference(BaseModel):
    kind: LegacyKind
    resource_id: UUID


class References(BaseModel):
    revision: int = Field(ge=1)
    links: list[Reference] = Field(max_length=5000)


@router.post('/{project_id}/links')
def replace_links(project_id: UUID, body: References, user=Depends(device_user)):
    authorized(user, project_id, True)
    desired = {(r.kind, r.resource_id) for r in body.links}
    with connection(user['id']) as db:
        current = collections.project(db, project_id, True)
        rows = db.execute('SELECT kind,resource_id FROM project_collection_links WHERE project_id=%s AND kind=ANY(%s)', (project_id,LEGACY_KINDS)).fetchall()
        before = {(r['kind'], r['resource_id']) for r in rows}
        if desired == before:
            return dict(revision=current['revision'], links=rows)
        if current['revision'] != body.revision or current['archived']:
            raise HTTPException(409, 'Projekt inzwischen geändert. Bitte erneut abgleichen.')
        for kind, identity in desired - before:
            collections.grant(user, kind)
            if collections.resource(db, kind, identity) is None:
                raise HTTPException(404, 'Projektquelle nicht verfügbar oder nicht mehr freigegeben.')
        for kind, identity in before - desired:
            db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s', (project_id, kind, identity))
        for kind, identity in desired - before:
            db.execute('INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,%s,%s)', (project_id, kind, identity))
        revision = db.execute('UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=%s RETURNING revision', (project_id,)).fetchone()['revision']
    return dict(revision=revision, links=[dict(kind=k, resource_id=i) for k, i in sorted(desired)])


@router.post("/{project_id}/items")
def create_item(project_id: UUID, body: projects.CreateItem, user=Depends(device_user)):
    authorized(user, project_id, True)
    return projects.create_item(project_id, body, user)


@router.post("/{project_id}/items/{identity}")
def edit(project_id: UUID, identity: UUID, body: projects.EditItem, user=Depends(device_user)):
    authorized(user, project_id, True)
    data = snapshot(project_id, user)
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
    return projects.edit_item(project_id, identity, body, user)


@router.post("/{project_id}/items/{identity}/archive")
def archive(project_id: UUID, identity: UUID, body: projects.ArchiveItem, user=Depends(device_user)):
    authorized(user, project_id, True)
    data = snapshot(project_id, user)
    row = next((r for r in [data["project"], *data["items"]] if r["id"] == identity), None)
    if row and row["archived"] == body.archived:
        return row
    return projects.archive_item(project_id, identity, body, user)


@router.get("/{project_id}/activity")
def activity(project_id: UUID, user=Depends(device_user)):
    """Project results retain separate content capabilities."""
    authorized(user, project_id)
    require(user, "tasks")
    data = projects.overview(project_id, user)
    # Project material references already exist in items. Content stays behind its grant.
    for capability, key in (("notes", "notes"), ("drive", "files")):
        if capability not in user["capabilities"]:
            data[key] = []
        else:
            require(user, capability)
            data[key] = [
                {k: row[k] for k in ("id", "title", "name", "revision") if k in row} for row in data[key]
            ]
    with connection(user["id"]) as db:
        data["members"] = db.execute("SELECT u.id,u.name,u.email,m.role FROM project_collection_members m JOIN users u ON u.id=m.user_id WHERE m.project_id=%s ORDER BY u.name,u.id", (project_id,)).fetchall()
    return data


@router.get("/{project_id}/items/{identity}/runs")
def runs(project_id: UUID, identity: UUID, user=Depends(device_user)):
    authorized(user, project_id)
    require(user, "tasks")
    return projects.item_runs(project_id, identity, user)


@router.post("/{project_id}/items/{identity}/runs")
def start(project_id: UUID, identity: UUID, body: projects.StartItem, user=Depends(device_user)):
    authorized(user, project_id, True)
    require(user, "tasks")
    return projects.start_item(project_id, identity, body, user)


@router.post("/{project_id}/items/{identity}/automation")
def automation(project_id: UUID, identity: UUID, body: projects.AutomationConfig, user=Depends(device_user)):
    authorized(user, project_id, True)
    require(user, "tasks")
    return projects.configure_automation(project_id, identity, body, user)


def task_in(project_id, identity, user):
    authorized(user, project_id, True)
    require(user, "tasks")
    jobs.get_task(identity, user)
    with connection(user["id"]) as db:
        belongs = db.execute("SELECT 1 FROM project_runs WHERE project_id=%s AND task_id=%s UNION ALL SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='task' AND resource_id=%s", (project_id, identity, project_id, identity)).fetchone()
    if not belongs:
        raise HTTPException(404, "Auftrag gehört nicht zu diesem Projekt.")


@router.post("/{project_id}/tasks/{identity}/cancel")
def cancel(project_id: UUID, identity: UUID, user=Depends(device_user)):
    task_in(project_id, identity, user)
    return jobs.cancel_task(identity, user)


@router.post("/{project_id}/tasks/{identity}/rerun")
def rerun(project_id: UUID, identity: UUID, body: task_control.Rerun, user=Depends(device_user)):
    task_in(project_id, identity, user)
    return task_control.rerun(identity, body, user)
