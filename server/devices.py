"""Explicitly paired devices only receive their owner's permitted account data."""

import secrets
from uuid import UUID, uuid4
from typing import Literal, get_args
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ConfigDict
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .identity import digest
from .jobs import TaskRequest, public_task, submit, get_task, cancel_task, conversations, task_history
from .device_lifecycle import BackupDisposition
from .device_data import router as data_router

router = APIRouter(prefix="/api")
router.include_router(data_router)
bridge = APIRouter(prefix="/bridge")


Capability = Literal[
    "backup",
    "tasks",
    "artifacts",
    "memory",
    "memory_sync",
    "preferences_sync",
    "notifications",
    "desktop",
    "services",
    "inbox",
    "household",
    "notes",
    "projects",
    "code",
    "translate",
    "media",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "wake",
    "manage",
    "approvals",
    "system_read",
    "device_control",
    "browser",
]
CAPABILITIES = list(get_args(Capability))


class Permissions(BaseModel):
    capabilities: list[Capability] = Field(default_factory=lambda: CAPABILITIES.copy(), max_length=len(CAPABILITIES))
    protocol: Literal[1] = 1


class Device(Permissions):
    name: str = Field(min_length=1, max_length=90)


@router.get("/devices")
def devices(user=Depends(current_user), include_removed: bool = False):
    with connection() as db:
        db.execute("UPDATE devices d SET revoked=true,permissions_revision=permissions_revision+1,disconnected_at=coalesce(disconnected_at,now()) WHERE d.user_id=%s AND d.kind='mobile' AND NOT d.revoked AND NOT EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now())", (user['id'],))
        return db.execute(
            """SELECT d.id,d.name,d.kind,d.capabilities,d.protocol,d.revoked,d.disconnected_at,d.backup_disposition,d.wake_profile,d.inventory,d.inventory_seen,d.last_seen,d.last_backup,d.created,d.backup_operation,d.backup_error,d.last_check,d.last_restore,d.backup_seen,d.memory_synced_at,d.memory_synced_count,
            (SELECT a.result FROM desktop_actions a WHERE a.device_id=d.id AND a.user_id=d.user_id
             AND a.app='system_snapshot' AND a.state='completed' ORDER BY a.updated DESC LIMIT 1) AS snapshot,
            CASE WHEN backup_state='running' AND backup_seen<now()-interval '15 minutes' THEN 'interrupted' ELSE backup_state END AS backup_state
            FROM devices d WHERE d.user_id=%s AND (NOT d.removed OR %s) ORDER BY d.created""",
            (user["id"], include_removed),
        ).fetchall()


@router.post("/devices")
def pair(body: Device, user=Depends(current_user)):
    with connection() as db:
        return issue_device(db, user["id"], body.name, body.capabilities)


def issue_device(db, user_id, name, capabilities=None, target_device_id=None, target_revision=None):
    identity = target_device_id or uuid4()
    token = secrets.token_urlsafe(48)
    backup_token = secrets.token_urlsafe(48)
    user = db.execute("SELECT active FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
    if not user or not user["active"]:
        raise HTTPException(403, "Dieses Konto ist nicht aktiv.")
    if target_device_id:
        from .device_lifecycle import reconnect_target
        reconnect_target(db, identity, user_id, 'desktop', target_revision)
    if (
        db.execute(
            "SELECT count(*) AS n FROM devices WHERE user_id=%s AND NOT revoked AND id!=%s", (user_id, identity)
        ).fetchone()["n"]
        >= 20
    ):
        raise HTTPException(409, "Maximal 20 aktive Geräte pro Konto.")
    if target_device_id:
        db.execute('DELETE FROM sessions WHERE device_id=%s', (identity,))
        db.execute('''UPDATE devices SET name=%s,token_hash=%s,backup_hash=%s,capabilities=%s,
            revoked=false,disconnected_at=NULL,last_seen=NULL,permissions_revision=permissions_revision+1
            WHERE id=%s''', (name, digest(token), digest(backup_token), capabilities, identity))
        return {'id': identity, 'token': token, 'backup_token': backup_token}
    db.execute(
        "INSERT INTO devices(id,user_id,name,token_hash,backup_hash,capabilities,backup_target) VALUES (%s,%s,%s,%s,%s,%s,(SELECT target_id FROM storage_classes WHERE name='backup'))",
        (
            identity,
            user_id,
            name,
            digest(token),
            digest(backup_token),
            CAPABILITIES if capabilities is None else capabilities,
        ),
    )
    return {"id": identity, "token": token, "backup_token": backup_token}


@router.delete("/devices/{identity}")
def revoke(identity: UUID, user=Depends(current_user), remove: bool = False):
    from .device_lifecycle import disconnect

    return disconnect(identity, user["id"], remove=remove)


@router.get("/devices/{identity}/disconnection")
def disconnection(identity: UUID, user=Depends(current_user)):
    from .device_lifecycle import overview

    return overview(identity, user["id"])


@router.post("/devices/{identity}/backup-disposition")
def backup_disposition(identity: UUID, body: BackupDisposition, user=Depends(current_user)):
    from .device_lifecycle import decide

    return decide(identity, user["id"], body)


@router.put("/devices/{identity}/permissions")
def permissions(identity: UUID, body: Permissions, user=Depends(current_user)):
    with connection() as db:
        kind = db.execute('SELECT kind,capabilities FROM devices WHERE id=%s AND user_id=%s FOR UPDATE', (identity, user['id'])).fetchone()
        if kind and user.get('device_kind') == 'mobile' and not set(body.capabilities) <= set(kind['capabilities']):
            raise HTTPException(403, 'Zusätzliche Gerätefreigaben bitte mit deinem persönlichen Browserkonto bestätigen.')
        if kind and kind['kind'] == 'mobile':
            from .mobile_devices import AREAS
            if not set(body.capabilities) <= set(AREAS):
                raise HTTPException(422, 'Mobile Geräte erhalten nur mobile Datenbereiche.')
        row = db.execute(
            "UPDATE devices SET capabilities=%s,permissions_revision=permissions_revision+1 WHERE id=%s AND user_id=%s AND NOT revoked RETURNING id,capabilities,protocol",
            (body.capabilities, identity, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Gerät nicht gefunden.")
    return row


def require(user, capability):
    # Recheck at every tool call; a long-lived transport does not retain revoked rights.
    with connection() as db:
        valid = db.execute(
            "SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=%s AND d.user_id=%s AND NOT d.revoked AND u.active AND %s=ANY(d.capabilities) AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now()))",
            (user["device_id"], user["id"], capability),
        ).fetchone()
    if not valid:
        raise HTTPException(403, "Diese Gerätefähigkeit ist nicht freigegeben.")


def token_user(token, backup=False):
    if not token or len(token) > 200:
        raise HTTPException(401, "Gerät nicht verbunden.")
    with connection() as db:
        row = db.execute(
            """SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(
          SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked
          AND CASE WHEN %s THEN d.backup_hash ELSE d.token_hash END =%s) FOR SHARE OF u""",
            (backup, digest(token)),
        ).fetchone()
        if not row:
            raise HTTPException(401, "Gerät nicht verbunden oder Zugriff beendet.")
        device = db.execute(
            """SELECT id AS device_id,notification_cursor,capabilities,protocol,permissions_revision FROM devices
            WHERE user_id=%s AND NOT revoked AND CASE WHEN %s THEN backup_hash ELSE token_hash END=%s FOR UPDATE""",
            (row['id'], backup, digest(token)),
        ).fetchone()
        if not device:
            raise HTTPException(401, "Gerät nicht verbunden oder Zugriff beendet.")
        row.update(device)
        if backup and "backup" not in row["capabilities"]:
            raise HTTPException(403, "Sicherungszugriff ist nicht freigegeben.")
        db.execute("UPDATE devices SET last_seen=now() WHERE id=%s", (row["device_id"],))
    from .data_ownership import DataOwner
    row['data_owner'] = DataOwner(row['id'])
    return row


def device_user(request: Request):
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        raise HTTPException(401, "Geräteschlüssel fehlt.")
    return token_user(token)


@bridge.get("/disconnect")
def disconnect_preview(user=Depends(device_user)):
    from .device_lifecycle import overview

    return overview(user["device_id"], user["id"])


@bridge.post("/disconnect")
def disconnect_self(request: Request):
    from .device_lifecycle import disconnect

    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 200:
        raise HTTPException(401, "Geräteschlüssel fehlt.")
    # A revoked token may only repeat this idempotent disconnect, never read data or change retention.
    with connection() as db:
        row = db.execute(
            "SELECT d.id,d.user_id FROM devices d JOIN users u ON u.id=d.user_id WHERE d.token_hash=%s AND u.active",
            (digest(token),),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Gerät nicht verbunden.")
    return disconnect(row["id"], row["user_id"])


@bridge.get("/me")
def identity(user=Depends(device_user)):
    with connection(user["id"]) as db:
        role = db.execute("SELECT lumen_data_role(ROW(%s,NULL)::lumen_data_owner) AS role", (user["id"],)).fetchone()["role"]
    return {**{k:v for k,v in user.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}, "can_create": role in ("manager", "editor"), "sync_features": ["note_collections_v1", "notifications_v1", "memory_sync_v1", "memory_context_v1", "memory_learning_v1", "memory_categories_v1", "knowledge_context_v1", "preferences_sync_v1"]}


@bridge.get('/persona')
def persona(user=Depends(device_user)):
    from .persona import read
    require(user,'tasks')
    result=read(user)
    require(user,'tasks')
    return {key:result[key] for key in ('profile','revision')}


@bridge.get("/sync")
def sync(user=Depends(device_user), after: UUID | None = None, memory_version: str | None = None):
    # A shared event lock gives each page a committed snapshot. The cursor version
    # rejects a changed snapshot before the desktop replaces its local mirror.
    with connection(user["id"]) as db:
        db.execute(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(user["data_owner"]),)
        )
        latest = db.execute(
            "SELECT COALESCE(max(id),0) AS n FROM events WHERE data_owner=%s AND payload->>'kind'='memory'",
            (user["data_owner"],),
        ).fetchone()["n"]
        version = f"{latest}:{user['permissions_revision']}"
        if memory_version is not None and memory_version != version:
            raise HTTPException(409, "Das geteilte Gedächtnis hat sich geändert. Abgleich neu beginnen.")
        memories = db.execute(
            "SELECT id,title,body,revision,updated FROM documents WHERE data_owner=%s AND kind='memory' AND confirmed AND NOT deleted AND id>%s ORDER BY id LIMIT 100",
            (user["data_owner"], after or UUID(int=0)),
        ).fetchall()
        tasks = db.execute(
            "SELECT id,title,prompt,kind,state,revision,generation,checkpoint,created FROM tasks WHERE actor_id=%s AND target=%s AND state='waiting_device' AND expires>now() ORDER BY created LIMIT 100",
            (user["id"], str(user["device_id"])),
        ).fetchall()
        notifications = db.execute(
            """SELECT * FROM notifications WHERE data_owner=%s AND id>%s
            AND id<COALESCE((SELECT min(id) FROM notifications WHERE data_owner=%s AND id>%s AND (visible_after>now() OR snoozed_until>now())),9223372036854775807)
            ORDER BY id LIMIT 100""",
            (
                user["data_owner"],
                user["notification_cursor"],
                user["data_owner"],
                user["notification_cursor"],
            ),
        ).fetchall()
    memories = memories if "memory" in user["capabilities"] else []
    tasks = tasks if {"desktop", "tasks"} <= set(user["capabilities"]) else []
    notifications = notifications if "notifications" in user["capabilities"] else []
    return {
        "memories": memories,
        "memory_cursor": str(memories[-1]["id"]) if len(memories) == 100 else None,
        "memory_version": version,
        "capabilities": user["capabilities"],
        "tasks": tasks,
        "notifications": [{k:v for k,v in row.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")} for row in notifications],
        "notification_protocol": 1,
        "user_id": str(user['id']),
    }


class PairedTaskRequest(TaskRequest):
    model_config = ConfigDict(extra="allow")


@bridge.post("/tasks")
def send_task(body: PairedTaskRequest, user=Depends(device_user)):
    require(user, "tasks")
    if body.target != "server":
        raise HTTPException(403, "Geräte können hier nur Serveraufträge senden.")
    from .sync_migration import legacy_task
    body = legacy_task(body, user)
    if any(ref.mode == "copy" for ref in body.attachments):
        raise HTTPException(403, "Kontextkopien bitte in der Web-Vorschau ausdrücklich bestätigen.")
    if any(ref.kind == "file" for ref in body.attachments):
        require(user, "artifacts")
    return public_task(submit(body, user))


@bridge.get("/conversations")
def device_conversations(before: UUID | None = None, user=Depends(device_user)):
    require(user, "tasks")
    return conversations(before=before, user=user)


@bridge.get("/task-receipts/{key}")
def task_receipt(key: UUID, user=Depends(device_user)):
    """Resolve an uncertain submission without submitting its prompt again."""
    from .desktop_app_tasks import check_reader, read_result

    require(user, "tasks")
    with connection(user["id"]) as db:
        check_reader(db, user)
        candidate = db.execute(
            "SELECT id FROM tasks WHERE actor_id=%s AND idempotency_key=%s",
            (user["id"], str(key)),
        ).fetchone()
        if not candidate:
            check_reader(db, user)
            return None
        read_result(db, candidate['id'], user)
        # Keep the receipt DTO; the general task getter adds unrelated metadata.
        row = db.execute('SELECT * FROM tasks WHERE id=%s AND actor_id=%s AND idempotency_key=%s',
                         (candidate['id'], user['id'], str(key))).fetchone()
        result = public_task(row) if row else None
        read_result(db, candidate['id'], user)
        return result


@bridge.get("/tasks/{identity}")
def task(identity: UUID, user=Depends(device_user)):
    require(user, "tasks")
    row = get_task(identity, user)
    return public_task(row)


@bridge.get("/tasks/{identity}/history")
def device_history(identity: UUID, user=Depends(device_user)):
    task(identity, user)
    return task_history(identity, user)


class Result(BaseModel):
    generation: int = Field(default=1, ge=1)
    result: str = Field(max_length=200000)
    revision: int = Field(ge=1)


@bridge.post("/tasks/{identity}/complete")
def complete(identity: UUID, body: Result, user=Depends(device_user)):
    require(user, "desktop")
    require(user, "tasks")
    with connection(user["id"]) as db:
        previous = db.execute(
            "SELECT * FROM tasks WHERE id=%s AND actor_id=%s AND target=%s FOR UPDATE",
            (identity, user["id"], str(user["device_id"])),
        ).fetchone()
        if (
            previous
            and previous["generation"] == body.generation
            and previous["state"] == "completed"
            and previous["revision"] == body.revision + 1
            and previous["result"] == body.result
        ):
            return {"ok": True, "replayed": True}
        from .context import validate, sources

        if previous:
            validate(db, previous["attachments"], destination=previous["data_owner"])
            sources(db, previous["context_ids"], destination=previous["data_owner"])
        row = db.execute(
            "UPDATE tasks SET result=%s,state='completed',revision=revision+1,updated=now() WHERE id=%s AND actor_id=%s AND target=%s AND (state='device_running' AND lease_until>now() OR state='waiting_device' AND generation=1) AND expires>now() AND revision=%s AND generation=%s RETURNING id",
            (
                body.result,
                identity,
                user["id"],
                str(user["device_id"]),
                body.revision,
                body.generation,
            ),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Auftrag ist nicht mehr zur Übergabe offen.")
        from .files import result_artifact
        from .content import event

        artifact = result_artifact(db, previous, body.result)
        db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (artifact, identity))
        event(db, previous["data_owner"], "task.completed", {"id": str(identity)})
    return {"ok": True}


@bridge.post("/backup-complete")
def backup_complete(user=Depends(device_user)):
    require(user, "backup")
    with connection() as db:
        db.execute("UPDATE devices SET last_backup=now() WHERE id=%s", (user["device_id"],))
    return {"ok": True, "source": "device-reported"}


class Ack(BaseModel):
    notification_id: int = Field(ge=1)


@bridge.post("/ack")
def acknowledge(body: Ack, user=Depends(device_user)):
    require(user, "notifications")
    with connection() as db:
        valid = db.execute(
            "SELECT 1 FROM notifications WHERE id=%s AND user_id=%s AND data_owner=%s",
            (body.notification_id, user["id"], user["data_owner"]),
        ).fetchone()
        if not valid:
            raise HTTPException(404, "Benachrichtigung nicht gefunden.")
        db.execute(
            "UPDATE devices SET notification_cursor=GREATEST(notification_cursor,%s) WHERE id=%s",
            (body.notification_id, user["device_id"]),
        )
    return {"ok": True}


@bridge.post("/tasks/{identity}/cancel")
def cancel(identity: UUID, user=Depends(device_user)):
    task(identity, user)
    return cancel_task(identity, user)


@bridge.get("/artifacts/{identity}")
def artifact(identity: UUID, user=Depends(device_user), request: Request = None):
    from .files import file_record, download

    require(user, "artifacts")
    row = file_record(identity, user)
    if row["purpose"] == "user":
        from .desktop_actions import _file_action_reader
        from .files import _download

        proof = None
        def authorize(db):
            nonlocal proof
            proof, file = _file_action_reader(db, identity, user, proof)
            return file
        return _download(identity, False, user, request, authorize=authorize)
    if row["purpose"] != "task_result":
        raise HTTPException(404, "Datei nicht gefunden.")
    return download(identity, False, user, request)


class SyncReceipt(BaseModel):
    version: str = Field(pattern=r"^[0-9]+:[0-9]+$", max_length=90)


@bridge.post("/sync-complete")
def sync_complete(body: SyncReceipt, user=Depends(device_user)):
    require(user, "memory")
    with connection() as db:
        db.execute(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(user["data_owner"]),)
        )
        device = db.execute(
            "SELECT permissions_revision,capabilities FROM devices WHERE id=%s AND NOT revoked FOR UPDATE",
            (user["device_id"],),
        ).fetchone()
        if not device or "memory" not in device["capabilities"]:
            raise HTTPException(403, "Gedächtniszugriff beendet.")
        latest = db.execute(
            "SELECT COALESCE(max(id),0) AS n FROM events WHERE data_owner=%s AND payload->>'kind'='memory'",
            (user["data_owner"],),
        ).fetchone()["n"]
        if body.version != f"{latest}:{device['permissions_revision']}":
            raise HTTPException(409, "Der Abgleich ist nicht mehr aktuell.")
        count = db.execute(
            "SELECT count(*) AS n FROM documents WHERE data_owner=%s AND kind='memory' AND confirmed AND NOT deleted",
            (user["data_owner"],),
        ).fetchone()["n"]
        db.execute(
            "UPDATE devices SET memory_synced_at=now(),memory_synced_version=%s,memory_synced_count=%s WHERE id=%s",
            (body.version, count, user["device_id"]),
        )
    return {"ok": True}


@bridge.get("/connection")
def connection_status(user=Depends(device_user)):
    with connection() as db:
        device = db.execute(
            "SELECT name,capabilities,last_seen,last_backup,last_check,last_restore,backup_state,backup_error,memory_synced_at,memory_synced_count FROM devices WHERE id=%s AND user_id=%s AND NOT revoked",
            (user["device_id"], user["id"]),
        ).fetchone()
        if not device:
            raise HTTPException(403, "Verbindung beendet.")
        rights = device["capabilities"]
        tasks = (
            db.execute(
                "SELECT id,title,state,target,generation FROM tasks WHERE data_owner=%s AND actor_id=%s ORDER BY created DESC LIMIT 20",
                (user["data_owner"], user["id"]),
            ).fetchall()
            if "tasks" in rights
            else []
        )
        return {
            "name": device["name"],
            "capabilities": rights,
            "tasks": tasks,
            "backup": {
                key: device[key]
                for key in ("last_backup", "last_check", "last_restore", "backup_state", "backup_error")
            }
            if "backup" in rights
            else None,
            "memory": {key: device[key] for key in ("memory_synced_at", "memory_synced_count")}
            if "memory" in rights
            else None,
        }


class Inventory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector: str = Field(max_length=40)
    os: str = Field(max_length=170)
    architecture: str = Field(max_length=40)
    lumen: str = Field(max_length=80)
    status_access: bool | None = None
    supported: list[Literal["system_snapshot", "wake", "services", "update"]] = Field(max_length=4)


@bridge.post("/inventory")
def inventory(body: Inventory, user=Depends(device_user)):
    with connection() as db:
        db.execute(
            "UPDATE devices SET inventory=%s,inventory_seen=now() WHERE id=%s AND NOT revoked",
            (Jsonb(body.model_dump(exclude_none=True)), user["device_id"]),
        )
    return {"ok": True}


class SystemAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@bridge.post("/system-access")
def system_access(body: SystemAccess, user=Depends(device_user)):
    with connection() as db:
        row = db.execute(
            "SELECT capabilities FROM devices WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE",
            (user["device_id"], user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Gerätezugriff beendet.")
        rights = [value for value in row["capabilities"] if value != "system_read"]
        if body.enabled:
            if "desktop" not in rights:
                raise HTTPException(403, "Desktop-Zugriff zuerst im Server freigeben.")
            rights.append("system_read")
        db.execute(
            "UPDATE devices SET capabilities=%s, permissions_revision=permissions_revision+1 WHERE id=%s",
            (rights, user["device_id"]),
        )
    return {"ok": True}


class Group(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=90, pattern=r"\S")
    devices: list[UUID] = Field(min_length=1, max_length=20)


@router.get("/device-groups")
def groups(user=Depends(current_user)):
    with connection() as db:
        return db.execute(
            "SELECT id,name,devices,updated FROM device_groups WHERE user_id=%s ORDER BY name", (user["id"],)
        ).fetchall()


@router.put("/device-groups/{identity}")
def save_group(identity: UUID, body: Group, user=Depends(current_user)):
    targets = sorted(set(body.devices))
    if len(targets) != len(body.devices):
        raise HTTPException(422, "Jeden Desktop nur einmal auswählen.")
    with connection() as db:
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        previous = db.execute("SELECT user_id FROM device_groups WHERE id=%s", (identity,)).fetchone()
        if previous and previous["user_id"] != user["id"]:
            raise HTTPException(404, "Gruppe nicht gefunden.")
        if (
            not previous
            and db.execute(
                "SELECT count(*) AS n FROM device_groups WHERE user_id=%s", (user["id"],)
            ).fetchone()["n"]
            >= 50
        ):
            raise HTTPException(409, "Maximal 50 Gerätegruppen pro Konto.")
        rows = db.execute(
            "SELECT id FROM devices WHERE id=ANY(%s) AND user_id=%s AND NOT revoked ORDER BY id FOR UPDATE",
            (targets, user["id"]),
        ).fetchall()
        if [r["id"] for r in rows] != targets:
            raise HTTPException(403, "Diese Geräteauswahl ist nicht freigegeben.")
        if db.execute(
            "SELECT 1 FROM device_groups WHERE user_id=%s AND name=%s AND id<>%s",
            (user["id"], body.name.strip(), identity),
        ).fetchone():
            raise HTTPException(409, "Dieser Gruppenname ist bereits vergeben.")
        return db.execute(
            "INSERT INTO device_groups(id,user_id,name,devices) VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,devices=EXCLUDED.devices,updated=now() RETURNING id,name,devices,updated",
            (identity, user["id"], body.name.strip(), targets),
        ).fetchone()


@router.delete("/device-groups/{identity}")
def delete_group(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        db.execute("DELETE FROM device_groups WHERE id=%s AND user_id=%s", (identity, user["id"]))
    return {"ok": True}
