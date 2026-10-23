"""Human-managed, Drive shares; never grant account-wide membership."""
from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .content import event
from .db import connection

router = APIRouter(prefix="/api/drive/shares")
Kind = Literal["file", "folder"]


class Share(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    revision: int = Field(ge=1)
    role: Literal["reader","editor"] = "reader"
    share_id: UUID | None = None


def target(db, kind, identity, *, locked=False):
    suffix = " FOR SHARE" if locked else ""
    if kind == "file":
        row = db.execute("SELECT * FROM files WHERE id=%s AND purpose='user' AND NOT trashed"+suffix, (identity,)).fetchone()
    else:
        row = db.execute("SELECT * FROM file_folders WHERE id=%s AND NOT trashed"+suffix, (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Datei oder Ordner nicht verfügbar.")
    return row, row["family"] if kind == "file" else row["id"]


def personal_manager(user):
    if user.get('task_id'):
        return False
    if not user.get('device_id'):
        return True
    return user.get('device_kind') == 'mobile' and {'drive', 'drive_sharing'} <= set(user.get('capabilities', []))


def mobile_access(db, user, kind, row):
    from .files import mobile_folder_access
    mobile_folder_access(db, user, row['workspace_id'], row['id'] if kind == 'folder' else row['folder_id'])


def manager(db, kind, identity, revision, user):
    if not personal_manager(user):
        raise HTTPException(403, "Freigaben nur persönlich in Lumen Drive ändern.")
    if user.get('device_kind') == 'mobile':
        from .mobile_devices import lock
        lock(db, user, 'drive'); lock(db, user, 'drive_sharing')
    row, resource = target(db, kind, identity)
    mobile_access(db, user, kind, row)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(row["workspace_id"]),))
    row, resource = target(db, kind, identity)
    if not db.execute("SELECT lumen_drive_can_share(%s,%s) AS allowed", (kind,resource)).fetchone()["allowed"]:
        raise HTTPException(403, "Nur der Eigentümer kann diese Freigaben ändern.")
    row, resource = target(db, kind, identity, locked=True)
    mobile_access(db, user, kind, row)
    if row["revision"] != revision or (kind == "file" and not row["current"]):
        raise HTTPException(409, "Datei oder Ordner inzwischen geändert. Bitte neu laden.")
    return row, resource


def view(db, kind, identity, user):
    row, resource = target(db, kind, identity)
    mobile_access(db, user, kind, row)
    db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(row["workspace_id"]),))
    row, resource = target(db, kind, identity)
    mobile_access(db, user, kind, row)
    direct = db.execute("SELECT id,recipient_id,created,role FROM drive_shares WHERE resource_kind=%s AND resource_id=%s ORDER BY created,id", (kind,resource)).fetchall()
    parent = row.get("folder_id") if kind == "file" else row["parent_id"]
    inherited = db.execute("""WITH RECURSIVE parents AS (
        SELECT id,parent_id,name,ARRAY[id] AS path FROM file_folders WHERE id=%s AND NOT trashed
        UNION ALL SELECT f.id,f.parent_id,f.name,p.path||f.id FROM file_folders f JOIN parents p ON f.id=p.parent_id
        WHERE NOT f.trashed AND cardinality(p.path)<32 AND NOT f.id=ANY(p.path))
        SELECT s.id,s.recipient_id,s.created,s.role,p.id AS folder_id,p.name AS folder_name FROM parents p
        JOIN drive_shares s ON s.resource_kind='folder' AND s.resource_id=p.id ORDER BY s.created,s.id""", (parent,)).fetchall()
    people = {r["recipient_id"] for r in direct+inherited}
    # Resolve only authorized IDs, never offer a server-wide account directory.
    with connection() as lookup:
        owner = lookup.execute("SELECT u.id,u.name FROM users u JOIN workspaces w ON w.owner_id=u.id WHERE w.id=%s", (row["workspace_id"],)).fetchone()
        names = {r["id"]:r for r in lookup.execute("SELECT id,name,email FROM users WHERE id=ANY(%s::uuid[])", (list(people),)).fetchall()}
    def member(grant):
        return dict(id=grant["id"],recipient=names[grant["recipient_id"]],created=grant["created"],role=grant["role"])
    allowed = db.execute("SELECT lumen_drive_can_share(%s,%s) AS allowed", (kind,resource)).fetchone()["allowed"]
    return dict(owner=owner,can_manage=allowed and personal_manager(user),revision=row["revision"],
                members=[member(s) for s in direct],inherited=[dict(member(s),folder={"id":s["folder_id"],"name":s["folder_name"]}) for s in inherited])


@router.get("/{kind}/{identity}")
def listing(kind: Kind, identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return view(db,kind,identity,user)


@router.post("/{kind}/{identity}")
def add(kind: Kind, identity: UUID, body: Share, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row, resource = manager(db,kind,identity,body.revision,user)
        with connection() as lookup:
            person = lookup.execute("SELECT id,name,email FROM users WHERE lower(email)=%s AND active", (body.email.strip().lower(),)).fetchone()
        if not person or person["id"] == user["id"]:
            raise HTTPException(400, "Aktives anderes Lumen-Konto auf diesem Server erforderlich.")
        existing=db.execute("SELECT id,role FROM drive_shares WHERE resource_kind=%s AND resource_id=%s AND recipient_id=%s",(kind,resource,person["id"])).fetchone()
        if (body.share_id is not None and (not existing or existing["id"]!=body.share_id)) or (existing and existing["role"]!=body.role and existing["id"]!=body.share_id):
            raise HTTPException(409,"Freigabe inzwischen geändert. Bitte neu laden.")
        share = db.execute("""INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(resource_kind,resource_id,recipient_id)
            DO UPDATE SET role=excluded.role,id=CASE WHEN drive_shares.role=excluded.role THEN drive_shares.id ELSE excluded.id END RETURNING id,created,role""", (uuid4(),kind,resource,user["id"],person["id"],body.role)).fetchone()
        event(db,row["workspace_id"],"drive.share_changed",{"kind":kind,"id":str(identity)})
        return dict(share,recipient=person)


@router.delete("/{kind}/{identity}/{share}")
def remove(kind: Kind, identity: UUID, share: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        row, resource = manager(db,kind,identity,revision,user)
        if not db.execute("DELETE FROM drive_shares WHERE id=%s AND resource_kind=%s AND resource_id=%s RETURNING id", (share,kind,resource)).fetchone():
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
        event(db,row["workspace_id"],"drive.share_changed",{"kind":kind,"id":str(identity)})
    return {"ok":True}


def write_access(db, scope, *, file=None, folder=None):
    if file is not None:
        allowed=db.execute("SELECT lumen_drive_file_write(workspace_id,family) AS yes FROM files WHERE id=%s AND workspace_id=%s AND purpose='user'",(file,scope)).fetchone()
    else:
        allowed=db.execute("SELECT lumen_drive_folder_write(%s,%s) AS yes",(scope,folder)).fetchone()
    if not allowed or not allowed["yes"]:
        raise HTTPException(403,"Dieser Inhalt ist nicht zum Bearbeiten freigegeben.")
