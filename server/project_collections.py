"""Projects group existing resources without changing their ownership or access."""

from typing import Literal
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb

from .devices import device_user, require

Kind = Literal["file", "note", "conversation", "task", "project_task", "folder", "url"]




class Link(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    kind: Kind
    resource_id: UUID


def paired(user=Depends(device_user)):
    require(user, "projects")
    return user


def grant(user, kind, *, db=None, identity=None):
    if user.get('device_kind') == 'mobile' and db is not None and identity is not None and kind in ('file', 'folder'):
        from .mobile_devices import lock, file_area
        if kind == 'file':
            row=db.execute("""SELECT f.purpose,lumen_photo_contains(f.data_owner,f.folder_id) AS photo
                FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner
                WHERE a.id=%s AND NOT a.trashed AND f.current AND NOT f.trashed""",(identity,)).fetchone()
            if not row:raise HTTPException(404,'Die Projektdatei ist nicht mehr freigegeben.')
            area=file_area(row)
        else:
            row=db.execute('SELECT lumen_photo_contains(data_owner,id) AS photo FROM file_folders WHERE id=%s AND NOT trashed',(identity,)).fetchone()
            if not row:raise HTTPException(404,'Der Projektordner ist nicht mehr freigegeben.')
            area='photos' if row['photo'] else 'drive'
        with db.transaction():
            lock(db,user,area)
        return
    if "device_id" in user:
        require(user, {"file": "drive", "photo": "photos", "note": "notes", "conversation": "tasks",
                       "task": "tasks", "project_task": "projects", "folder": "drive", "url": "projects"}[kind])


def mobile_file_areas(db,user):
    from .mobile_devices import lock
    areas=set()
    for area in ('drive','photos'):
        try:
            with db.transaction():
                lock(db,user,area)
                areas.add(area)
        except HTTPException as error:
            if error.status_code!=403:raise
    return areas


def project(db, identity, write=False, revision=None):
    row = db.execute(
        "SELECT *,lumen_collection_role(id) AS role FROM project_collections WHERE id=%s" +
        (" FOR UPDATE" if write else ""), (identity,),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Projekt nicht gefunden oder nicht mehr freigegeben.")
    if write and row["role"] not in ("manager", "editor"):
        raise HTTPException(403, "Dieses Projekt ist nur zum Lesen freigegeben.")
    if revision is not None and row["revision"] != revision:
        raise HTTPException(409, "Projekt inzwischen geändert. Bitte neu laden.")
    return row


def public(row):
    return {key: row[key] for key in ("id", "title", "notes", "archived", "revision", "created", "updated", "role")}


def changed(db, identity, payload):
    from .automation_policy import event_payload
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("project:" + str(identity),))
    db.execute("INSERT INTO events(project_id,kind,payload) VALUES(%s,'project.changed',%s)", (identity, Jsonb(event_payload(payload))))


def file_link_anchor(db, project_id, source_id, *, historical=False):
    # Selection only; the shared preview fence must lock and recheck this exact anchor.
    return db.execute("""SELECT l.resource_id,l.created,a.family,a.data_owner
        FROM project_collection_links l JOIN files a ON a.id=l.resource_id
        JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner
        WHERE l.project_id=%s AND l.kind='file' AND f.id=%s
        AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND NOT f.trashed
        AND (%s OR f.current) ORDER BY l.created,l.resource_id LIMIT 1""",
        (project_id, source_id, historical)).fetchone()






def resource(db, kind, identity):
    # Every lookup uses the caller's existing resource RLS, never project membership.
    if kind == "file":
        return db.execute("SELECT id,name AS title,mime,size,version AS revision FROM files WHERE id=%s AND purpose='user' AND current AND NOT trashed", (identity,)).fetchone()
    if kind == "note":
        return db.execute("SELECT id,title,revision,ai_allowed FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (identity,)).fetchone()
    if kind == 'folder':
        return db.execute('SELECT id,name AS title,revision FROM file_folders WHERE id=%s AND NOT trashed',(identity,)).fetchone()
    if kind == 'url':
        return db.execute('SELECT id,title,url,revision FROM project_web_links WHERE id=%s',(identity,)).fetchone()
    if kind == "conversation":
        return db.execute("""SELECT id,conversation_id,title,state,revision,
            coalesce((SELECT CASE WHEN metadata->>'purpose' IN ('analysis','research') THEN metadata->>'purpose' ELSE 'assistant' END
            FROM project_chat_contexts WHERE task_id=tasks.id),'assistant') AS kind
            FROM tasks WHERE conversation_id=%s AND kind='assistant' AND NOT dismissed ORDER BY created DESC,id DESC LIMIT 1""", (identity,)).fetchone()
    if kind == "task":
        return db.execute("SELECT id,title,kind,state,revision FROM tasks WHERE id=%s AND kind!='assistant' AND NOT dismissed", (identity,)).fetchone()
    if kind != 'project_task':
        raise HTTPException(422,'Unbekannte Projektmaterialart.')
    return db.execute("""SELECT id,title,kind,done,archived,revision,
        CASE WHEN done THEN 'completed' ELSE coalesce((SELECT state FROM lumen_project_run_states(project_id) WHERE item_id=project_items.id),'open') END AS state
        FROM project_items WHERE id=%s AND kind!='project'""", (identity,)).fetchone()


class WebLink(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    revision: int = Field(ge=1)
    title: str = Field(min_length=1,max_length=200)
    url: str = Field(min_length=1,max_length=4096)

    @field_validator('url')
    @classmethod
    def valid_url(cls,value):
        parsed=urlsplit(value)
        if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username is not None or parsed.password is not None or any(ord(c)<=32 or ord(c)==127 for c in value):
            raise ValueError('Bitte einen HTTP-/HTTPS-Link ohne Zugangsdaten angeben.')
        _ = parsed.port
        return parsed.geturl()

    @field_validator('title')
    @classmethod
    def nonblank(cls,value):
        if not value.strip():raise ValueError('Bitte einen Titel angeben.')
        return value.strip()


def store_web_link(db, identity, body, user):
    from .content import personal_owner

    storage = personal_owner(user)
    from .mobile_devices import lock

    lock(db, user, "projects")
    current = project(db, identity, True)
    saved = db.execute("SELECT * FROM project_web_links WHERE id=%s", (body.id,)).fetchone()
    if saved:
        linked = db.execute(
            "SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='url' AND resource_id=%s",
            (identity, body.id),
        ).fetchone()
        if (
            saved["owner_id"] == user["id"]
            and saved["title"] == body.title
            and saved["url"] == body.url
            and linked
        ):
            return public(current)
        raise HTTPException(409, "Linkkennung bereits verwendet.")
    if current["revision"] != body.revision or current["archived"]:
        raise HTTPException(409, "Projekt inzwischen geändert. Bitte neu laden.")
    inserted = db.execute(
        "INSERT INTO project_web_links(id,data_owner,owner_id,title,url) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id",
        (body.id, storage, user["id"], body.title, body.url),
    ).fetchone()
    if not inserted:
        raise HTTPException(409, "Linkkennung nicht verfügbar.")
    db.execute(
        "INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'url',%s)",
        (identity, body.id),
    )
    row = db.execute(
        "UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=%s RETURNING *",
        (identity,),
    ).fetchone()
    changed(db, identity, {"id": str(identity)})
    return public(dict(row, role=current["role"]))


def store_link(db, identity, body, user, remove=False):
    from .mobile_devices import lock

    lock(db, user, "projects")
    old = project(db, identity, True, body.revision)
    if old["archived"]:
        raise HTTPException(409, "Projekt ist archiviert.")
    if remove:
        db.execute(
            "DELETE FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s",
            (identity, body.kind, body.resource_id),
        )
    else:
        grant(user, body.kind, db=db, identity=body.resource_id)
        target = resource(db, body.kind, body.resource_id)
        if target is None:
            raise HTTPException(404, "Inhalt nicht verfügbar oder nicht freigegeben.")
        grant(user, body.kind, db=db, identity=target["id"])
        if body.kind != "file" or not file_link_anchor(db, identity, body.resource_id):
            db.execute(
                "INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (identity, body.kind, body.resource_id),
            )
    row = db.execute(
        "UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=%s RETURNING *",
        (identity,),
    ).fetchone()
    return public(dict(row, role=old["role"]))


def visible_item(db, item, user):
    visible = []
    for ref in item["attachments"]:
        kind = "file" if ref["kind"] == "photo" else ref["kind"]
        try:
            grant(user, ref['kind'], db=db, identity=ref['id'])
            if kind == 'conversation':
                from .context import source_metadata
                source = source_metadata(db, {key: ref[key] for key in ('id','kind','revision','mode')})
            else:
                source = resource(db, kind, ref["id"])
        except HTTPException:
            source = None
        visible.append({**ref, "title": source["title"] if source else "Inhalt nicht mehr verfügbar", "available": source is not None})
    return {**{key:value for key,value in item.items() if key not in ("code_entry_id","code_revision","last_action")}, "attachments": visible}


class QuestionSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    kind: Literal["note", "file", "conversation"]
    revision: int = Field(ge=1)


def question_source_page(db,identity,offset,user):
    from .context import FOLDER_TREE
    if user.get('device_kind')=='mobile':
        from .mobile_devices import lock
        lock(db,user,'projects')
    current = project(db, identity)
    folders = project_folders(db, identity)
    try:
        if user.get('device_kind')=='mobile':can_read_files=bool(mobile_file_areas(db,user))
        else:
            grant(user, 'file')
            can_read_files = True
    except HTTPException:
        can_read_files = False
    links = db.execute(FOLDER_TREE+"""SELECT * FROM (
      SELECT l.kind,coalesce(f.id,l.resource_id) AS id FROM project_collection_links l
      LEFT JOIN files a ON %s AND l.kind='file' AND a.id=l.resource_id AND a.purpose='user' AND NOT a.trashed
      LEFT JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner
        AND f.purpose='user' AND f.current AND NOT f.trashed
      WHERE l.project_id=%s AND l.kind IN ('note','file')
      UNION SELECT 'conversation',t.id FROM project_collection_links l JOIN tasks t ON t.conversation_id=l.resource_id
      WHERE l.project_id=%s AND l.kind='conversation' AND t.kind='assistant' AND t.state='completed' AND NOT t.dismissed
      UNION SELECT 'file',f.id FROM files f JOIN source_folders d ON f.folder_id=d.id AND f.data_owner=d.data_owner
      WHERE %s AND f.purpose='user' AND f.current AND NOT f.trashed
    ) refs ORDER BY kind,id LIMIT 51 OFFSET %s""", (folders, can_read_files, identity, identity, can_read_files, offset)).fetchall()
    items = []
    for link in links[:50]:
        value = None
        try:
            grant(user, link["kind"], db=db, identity=link["id"])
            if link['kind']=='conversation':
                value=db.execute("SELECT id,title,context_revision AS revision FROM tasks WHERE id=%s AND kind='assistant' AND state='completed' AND NOT dismissed",(link['id'],)).fetchone()
            else:value = resource(db, link["kind"], link["id"])
        except HTTPException:
            pass
        reason = "Inhalt nicht mehr verfügbar"
        if value:
            reason = "Diesen Inhalt separat in Lumen öffnen."
            if link["kind"] == "note":
                reason = "" if value["ai_allowed"] else "Diese Notiz ist für Lumen gesperrt."
            elif link["kind"] == "file":
                from .resource_text import capability
                available = capability(dict(value,name=value['title']))
                reason = '' if available['inspectable'] else available['reason']
            elif link['kind']=='conversation':reason=''
        items.append(dict(id=link["id"], kind=link["kind"], title=value["title"] if value else None,
                          revision=value["revision"] if value else None, eligible=not reason, reason=reason))
    return dict(project=public(current), items=items, next_offset=offset + 50 if len(links) > 50 else None)


def project_folders(db, identity):
    rows=db.execute("SELECT resource_id FROM project_collection_links WHERE project_id=%s AND kind='folder' LIMIT 5001",(identity,)).fetchall()
    if len(rows)>5000:raise HTTPException(413,'Maximal 5.000 Ordnerzuordnungen pro Projekt.')
    return [row['resource_id'] for row in rows]


def question_source_belongs(db,project_id,ref,*,historical=False):
    identity=ref.id
    if ref.kind=='file':
        # Exact link membership is distinct from availability (including a missing old file).
        if not historical and db.execute("SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='file' AND resource_id=%s",(project_id,identity)).fetchone():return True
        if file_link_anchor(db, project_id, identity, historical=historical):return True
        from .context import FOLDER_TREE
        return bool(db.execute(FOLDER_TREE+"""SELECT 1 FROM files f JOIN source_folders d
          ON f.folder_id=d.id AND f.data_owner=d.data_owner WHERE f.id=%s AND f.purpose='user'
          AND (%s OR f.current) AND NOT f.trashed""",(project_folders(db,project_id),identity,historical)).fetchone())
    if ref.kind=='conversation':
        row=db.execute("SELECT conversation_id FROM tasks WHERE id=%s AND kind='assistant' AND state='completed' AND NOT dismissed",(identity,)).fetchone()
        if not row:return False
        identity=row['conversation_id']
    if db.execute('SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s',(project_id,ref.kind,identity)).fetchone():return True
    return False
