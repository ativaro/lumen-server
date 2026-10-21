"""Outbound-only, one-file desktop requests. No local paths or executable commands."""

from typing import Literal
from contextlib import contextmanager
from datetime import datetime
from ipaddress import IPv4Address
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ConfigDict, field_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .devices import device_user, require
from .files import file_record, _consumer_file

router = APIRouter()
SAFE_TYPES = {
    "text/plain",
    "text/markdown",
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
}


class OpenArtifact(BaseModel):
    file_id: UUID


@router.post("/api/devices/{identity}/open-artifact")
def send(identity: UUID, body: OpenArtifact, user=Depends(current_user)):
    file = file_record(body.file_id, user)
    if file["mime"] not in SAFE_TYPES or file["size"] > 64 * 1024**2:
        raise HTTPException(400, "Dieser Dateityp ist für die Desktop-Vorschau nicht freigegeben.")
    with connection(user["id"]) as db:
        # Self-send must take UPDATE before its native reader takes SHARE on this device.
        with db.transaction():
            db.execute("RESET ROLE")
            active = db.execute("SELECT 1 FROM users WHERE id=%s AND active FOR SHARE", (user["id"],)).fetchone()
            target = db.execute(
                """SELECT d.id FROM devices d JOIN workspaces w ON w.owner_id=d.user_id AND w.private
                WHERE d.id=%s AND d.user_id=%s AND w.id=%s AND NOT d.revoked
                AND ARRAY['desktop','artifacts']::text[] <@ d.capabilities FOR UPDATE OF d""",
                (identity, user["id"], file["workspace_id"]),
            ).fetchone()
            db.execute("SET LOCAL ROLE lumen_app")
        if not active:
            raise HTTPException(403, "Das Benutzerkonto ist nicht mehr freigegeben.")
        if not target:
            raise HTTPException(403, "Gerät oder Dateibereich ist nicht freigegeben.")
        current = _consumer_file(db, body.file_id, user)
        if current["workspace_id"] != file["workspace_id"]:
            raise HTTPException(409, "Der Dateibereich wurde während der Anfrage geändert.")
        if current["mime"] not in SAFE_TYPES or current["size"] > 64 * 1024**2:
            raise HTTPException(400, "Dieser Dateityp ist für die Desktop-Vorschau nicht freigegeben.")
        with db.transaction():
            db.execute("RESET ROLE")
            if db.execute(
                "SELECT count(*) AS n FROM desktop_actions WHERE device_id=%s AND state='pending' AND expires>now()",
                (identity,),
            ).fetchone()["n"] >= 5:
                raise HTTPException(429, "Dieses Gerät hat bereits fünf offene Anfragen.")
            action = db.execute(
                "INSERT INTO desktop_actions(id,user_id,device_id,file_id) VALUES(%s,%s,%s,%s) RETURNING *",
                (uuid4(), user["id"], identity, body.file_id),
            ).fetchone()
            db.execute("SET LOCAL ROLE lumen_app")
        _consumer_file(db, body.file_id, user)
        return action


@router.get("/api/desktop-actions")
def history(user=Depends(current_user), device_id: UUID | None = None):
    with connection() as db:
        return db.execute(
            "SELECT *,expires<=now() AND state IN ('pending','claimed') AS expired FROM desktop_actions WHERE user_id=%s AND NOT dismissed AND (%s::uuid IS NULL OR device_id=%s OR wake_target=%s) ORDER BY created DESC LIMIT 50",
            (user["id"], device_id, device_id, device_id),
        ).fetchall()


@router.post("/api/desktop-actions/{identity}/dismiss")
def dismiss(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "SELECT state,expires<=now() AS expired FROM desktop_actions WHERE id=%s AND user_id=%s FOR UPDATE",
            (identity, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Anfrage nicht gefunden.")
        if row["state"] not in ("failed", "declined") and not (
            row["expired"] and row["state"] in ("pending", "claimed")
        ):
            raise HTTPException(409, "Nur erfolglose Versuche können entfernt werden.")
        # Keep execution receipts and request IDs so retries cannot execute twice.
        db.execute("UPDATE desktop_actions SET dismissed=true WHERE id=%s", (identity,))
    return {"ok": True}


@router.get("/bridge/actions")
def pending(user=Depends(device_user)):
    if "desktop" not in user["capabilities"]:
        return []
    with connection() as db:
        return db.execute(
            "SELECT id,app FROM desktop_actions WHERE device_id=%s AND user_id=%s AND state='pending' AND expires>now() AND (app IS NOT NULL OR %s) AND (app IS DISTINCT FROM 'wake' OR %s) AND (app IS DISTINCT FROM 'management' OR %s) AND (app IS DISTINCT FROM 'system_snapshot' OR %s) ORDER BY created LIMIT 5",
            (
                user["device_id"],
                user["id"],
                "artifacts" in user["capabilities"],
                "wake" in user["capabilities"],
                bool({"manage", "system_read"} & set(user["capabilities"])),
                "system_read" in user["capabilities"],
            ),
        ).fetchall()


def record(db, identity, user):
    require(user, "desktop")
    row = db.execute(
        """SELECT a.*,a.expires>now() AS valid
        FROM desktop_actions a WHERE a.id=%s AND a.device_id=%s AND a.user_id=%s FOR UPDATE OF a""",
        (identity, user["device_id"], user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Anfrage nicht gefunden.")
    if row["app"] == "system_snapshot":
        require(user, "system_read")
    if row["app"] == "management":
        from .device_management import validate_action

        validate_action(db, row)
    if row["app"] == "wake":
        require(user, "wake")
        target = db.execute(
            "SELECT 1 FROM devices WHERE id=%s AND user_id=%s AND NOT revoked AND wake_profile=%s",
            (row["wake_target"], user["id"], Jsonb(row["wake_profile"])),
        ).fetchone()
        if not target:
            raise HTTPException(403, "Die Weckfreigabe ist nicht mehr aktuell.")
    if row["file_id"]:
        require(user, "artifacts")
    if not row["valid"]:
        raise HTTPException(410, "Die Desktop-Anfrage ist abgelaufen.")
    return {**row, "name": None, "mime": None, "size": None, "sha256": None}


def _file_action_live(db, row):
    if not db.execute("SELECT %s::timestamptz>clock_timestamp() AS valid", (row["expires"],)).fetchone()["valid"]:
        raise HTTPException(410, "Die Desktop-Anfrage ist abgelaufen.")


def _file_action_reader(db, identity, user, expected=None):
    """Authorize one claimed file action on the download's existing actor transaction."""
    require(user, "desktop")
    require(user, "artifacts")
    actor = db.execute("SELECT current_role role,lumen_uid()::text actor").fetchone()
    if actor["role"] != "lumen_app" or actor["actor"] != str(user["id"]):
        raise HTTPException(403, "Die Dateitransaktion gehört nicht zu diesem Benutzer.")
    with db.transaction():
        db.execute("RESET ROLE")
        native = db.execute(
            """SELECT d.id FROM devices d JOIN users u ON u.id=d.user_id
            WHERE d.id=%s AND d.user_id=%s AND d.kind='desktop' AND NOT d.revoked AND u.active
            AND ARRAY['desktop','artifacts']::text[] <@ d.capabilities FOR SHARE OF d,u""",
            (user.get("device_id"), user["id"]),
        ).fetchone()
        db.execute("SET LOCAL ROLE lumen_app")
    if not native:
        raise HTTPException(403, "Die Desktop-Dateifreigabe wurde entzogen.")
    file = _consumer_file(db, identity, user)
    if file["purpose"] != "user" or file["trashed"]:
        raise HTTPException(404, "Datei nicht gefunden.")
    if file["mime"] not in SAFE_TYPES or not 0 <= file["size"] <= 64 * 1024**2:
        raise HTTPException(400, "Dieser Dateityp ist für die Desktop-Vorschau nicht freigegeben.")
    with db.transaction():
        db.execute("RESET ROLE")
        private = db.execute(
            "SELECT id FROM workspaces WHERE id=%s AND owner_id=%s AND private FOR SHARE",
            (file["workspace_id"], user["id"]),
        ).fetchone()
        candidate = expected[0] if expected else None
        if candidate is None:
            found = db.execute(
                """SELECT id FROM desktop_actions WHERE file_id=%s AND user_id=%s AND device_id=%s
                AND app IS NULL AND state='claimed' AND NOT dismissed AND expires>clock_timestamp()
                ORDER BY created,id LIMIT 1""", (identity, user["id"], user["device_id"]),
            ).fetchone()
            candidate = found["id"] if found else None
        action = record(db, candidate, user) if candidate else None
        db.execute("SET LOCAL ROLE lumen_app")
    if not private or not action:
        raise HTTPException(404, "Keine aktuelle Dateianfrage für diesen Desktop.")
    fields = ("id", "revision", "expires", "user_id", "device_id", "file_id", "app")
    proof = tuple(action[key] for key in fields)
    if (action["file_id"] != identity or action["app"] is not None
            or action["state"] != "claimed" or action["dismissed"] or (expected and proof != expected)):
        raise HTTPException(409, "Die Dateianfrage wurde geändert.")
    file = _consumer_file(db, identity, user)
    with db.transaction():
        db.execute("RESET ROLE")
        current = record(db, action["id"], user)
        db.execute("SET LOCAL ROLE lumen_app")
    if (tuple(current[key] for key in fields) != proof
            or current["state"] != "claimed" or current["dismissed"]):
        raise HTTPException(409, "Die Dateianfrage wurde geändert.")
    _file_action_live(db, current)
    return proof, file


@contextmanager
def _action_record(identity, user):
    require(user, "desktop")
    with connection() as lookup:
        candidate = lookup.execute(
            "SELECT file_id,app FROM desktop_actions WHERE id=%s AND device_id=%s AND user_id=%s",
            (identity, user["device_id"], user["id"]),
        ).fetchone()
    if not candidate:
        raise HTTPException(404, "Anfrage nicht gefunden.")
    if candidate["file_id"] is None:
        with connection() as db:
            row = record(db, identity, user)
            if row["file_id"] is not None or row["app"] != candidate["app"]:
                raise HTTPException(404, "Die Anfrage wurde geändert.")
            yield db, row
        return
    with connection(user["id"]) as db:
        _consumer_file(db, candidate["file_id"], user)
        with db.transaction():
            db.execute("RESET ROLE")
            row = record(db, identity, user)
            db.execute("SET LOCAL ROLE lumen_app")
        if row["file_id"] != candidate["file_id"] or row["app"] is not None:
            raise HTTPException(404, "Die Anfrage wurde geändert.")
        file = _consumer_file(db, row["file_id"], user)
        _file_action_live(db, row)
        yield db, {**row, **{key: file[key] for key in ("name", "mime", "size", "sha256")}}
        _consumer_file(db, row["file_id"], user)
        _file_action_live(db, row)


@router.get("/bridge/actions/{identity}")
def preview(identity: UUID, user=Depends(device_user)):
    with _action_record(identity, user) as (_, row):
        return row


class SystemSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    measured: datetime
    cpu: float | None = Field(default=None, ge=0, le=100)
    cores: int = Field(ge=1, le=65536)
    memory_total: int | None = Field(default=None, ge=0, le=2**60)
    memory_used: int | None = Field(default=None, ge=0, le=2**60)
    disk_total: int | None = Field(default=None, ge=0, le=2**60)
    disk_used: int | None = Field(default=None, ge=0, le=2**60)
    receive: float | None = Field(default=None, ge=0, le=10**15)
    send: float | None = Field(default=None, ge=0, le=10**15)


class ManagementResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["services", "restart-watch", "restart-jobs", "update-check", "update-apply"]
    version: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    services: dict[
        Literal["lumen-watch.service", "lumen-jobs.service", "lumen-server-connector.service"],
        Literal["active", "inactive", "failed", "activating", "deactivating", "unknown"],
    ] = Field(default_factory=dict)


class Decision(BaseModel):
    revision: int = Field(ge=1)
    state: Literal["claimed", "completed", "declined", "failed"]
    result: SystemSnapshot | ManagementResult | None = None


SERVICE_ORDER = ("lumen-server-connector.service", "lumen-watch.service", "lumen-jobs.service")
ServiceName = Literal["lumen-server-connector.service", "lumen-watch.service", "lumen-jobs.service"]


class ServiceCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["active", "inactive", "failed", "activating", "deactivating", "unknown"]
    load: Literal["loaded", "not-found", "error", "unknown"]
    expected: Literal["running", "optional", "on-demand", "unknown"]


class ServiceProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    checks: dict[ServiceName, ServiceCheck]
    current: ServiceName | None = None


@router.post("/bridge/actions/{identity}/progress")
def service_progress(identity: UUID, body: ServiceProgress, user=Depends(device_user)):
    checks = {name: check.model_dump() for name, check in body.checks.items()}
    count = len(checks)
    if set(checks) != set(SERVICE_ORDER[:count]) or body.current != (
        SERVICE_ORDER[count] if count < len(SERVICE_ORDER) else None
    ):
        raise HTTPException(422, "Ungültiger Prüffortschritt.")
    with _action_record(identity, user) as (db, row):
        if row["app"] != "management" or row["management"]["operation"] != "services":
            raise HTTPException(400, "Diese Aktion unterstützt keinen Prüffortschritt.")
        if row["state"] != "claimed" or row["revision"] != body.revision:
            raise HTTPException(409, "Diese Anfrage ist bereits bearbeitet.")
        previous = (row["progress"] or {}).get("checks", {})
        if any(checks.get(name) != value for name, value in previous.items()):
            raise HTTPException(409, "Bereits gemeldete Prüfergebnisse dürfen sich nicht ändern.")
        db.execute(
            "UPDATE desktop_actions SET progress=%s,updated=now() WHERE id=%s",
            (Jsonb(dict(checks=checks, current=body.current)), identity),
        )
    return {"ok": True}


@router.post("/bridge/actions/{identity}")
def decision(identity: UUID, body: Decision, user=Depends(device_user)):
    with _action_record(identity, user) as (db, row):
        result = body.result.model_dump(mode="json") if body.result else None
        expected = row["app"] in ("system_snapshot", "management") and body.state == "completed"
        if result and (row["app"] == "management") != isinstance(body.result, ManagementResult):
            raise HTTPException(400, "Unpassendes Geräteergebnis.")
        if row["app"] == "management" and result and result["operation"] != row["management"]["operation"]:
            raise HTTPException(400, "Unpassende Verwaltungsaktion.")
        if (
            row["app"] == "management"
            and result
            and row["management"]["operation"] == "update-apply"
            and result["version"] != row["management"]["revision"]
        ):
            raise HTTPException(400, "Die Update-Version stimmt nicht mit dem Auftrag überein.")
        if expected != (result is not None):
            raise HTTPException(400, "Diese Desktop-Anfrage benötigt einen passenden Systemstatus.")
        if body.state == "completed" and row["progress"] is not None:
            checks = row["progress"]["checks"]
            if len(checks) != len(SERVICE_ORDER) or result["services"] != {
                name: value["state"] for name, value in checks.items()
            }:
                raise HTTPException(409, "Die Diensteprüfung ist noch nicht vollständig.")
        if row["revision"] == body.revision + 1 and row["state"] == body.state and row["result"] == result:
            return {**row, "replayed": True}
        previous = "pending" if body.state in ("claimed", "declined") else "claimed"
        if row["state"] != previous or row["revision"] != body.revision:
            raise HTTPException(409, "Diese Anfrage ist bereits bearbeitet.")
        with db.transaction():
            if row["file_id"] is not None:
                db.execute("RESET ROLE")
            updated = db.execute(
                "UPDATE desktop_actions SET state=%s,result=%s,revision=revision+1,updated=now() WHERE id=%s AND user_id=%s AND device_id=%s RETURNING *",
                (body.state, Jsonb(result) if result is not None else None, identity, user["id"], user["device_id"]),
            ).fetchone()
            if row["file_id"] is not None:
                db.execute("SET LOCAL ROLE lumen_app")
        return updated


class Launch(BaseModel):
    app: Literal["system", "system_snapshot"]


@router.post("/api/devices/{identity}/launch")
def launch(identity: UUID, body: Launch, user=Depends(current_user)):
    with connection() as db:
        return enqueue(db, identity, body.app, user)


def enqueue(db, identity, app, user, batch_id=None):
    device = db.execute(
        "SELECT id,capabilities FROM devices WHERE id=%s AND user_id=%s AND NOT revoked AND 'desktop'=ANY(capabilities) FOR UPDATE",
        (identity, user["id"]),
    ).fetchone()
    if not device:
        raise HTTPException(403, "Dieser Desktop ist nicht freigegeben.")
    if app == "system_snapshot" and "system_read" not in device["capabilities"]:
        raise HTTPException(403, "Systemabfragen sind in der Serververbindung deaktiviert.")
    if (
        db.execute(
            "SELECT count(*) AS n FROM desktop_actions WHERE device_id=%s AND state='pending' AND expires>now()",
            (identity,),
        ).fetchone()["n"]
        >= 5
    ):
        raise HTTPException(429, "Es warten bereits fünf Desktop-Anfragen.")
    return db.execute(
        "INSERT INTO desktop_actions(id,user_id,device_id,app,batch_id) VALUES(%s,%s,%s,%s,%s) RETURNING *",
        (uuid4(), user["id"], identity, app, batch_id),
    ).fetchone()


@router.get("/api/desktop-actions/{identity}")
def action_status(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "SELECT *,expires<=now() AND state IN ('pending','claimed') AS expired FROM desktop_actions WHERE id=%s AND user_id=%s",
            (identity, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Desktop-Anfrage nicht gefunden.")
        return row


class Diagnostics(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    devices: list[UUID] = Field(min_length=1, max_length=20)


@router.post("/api/device-diagnostics")
def diagnose(body: Diagnostics, user=Depends(current_user)):
    targets = sorted(set(body.devices))
    if len(targets) != len(body.devices):
        raise HTTPException(422, "Jeden Desktop nur einmal auswählen.")
    with connection() as db:
        # Serialize receipts per owner; max 20 devices, no new queue or worker.
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        previous = db.execute(
            "SELECT *,expires<=now() AND state IN ('pending','claimed') AS expired FROM desktop_actions WHERE user_id=%s AND batch_id=%s ORDER BY device_id",
            (user["id"], body.request_id),
        ).fetchall()
        if previous:
            if [row["device_id"] for row in previous] != targets:
                raise HTTPException(409, "Diese Anfrage gehört zu einer anderen Geräteauswahl.")
            return {"id": body.request_id, "actions": previous}
        # One transaction: unauthorized/full targets cannot leave partial requests.
        actions = [enqueue(db, target, "system_snapshot", user, body.request_id) for target in targets]
        return {"id": body.request_id, "actions": actions}


@router.get("/api/device-diagnostics/{identity}")
def diagnostic_status(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        rows = db.execute(
            "SELECT *,expires<=now() AND state IN ('pending','claimed') AS expired FROM desktop_actions WHERE user_id=%s AND batch_id=%s ORDER BY device_id",
            (user["id"], identity),
        ).fetchall()
        if not rows:
            raise HTTPException(404, "Diagnose nicht gefunden.")
        return {"id": identity, "actions": rows}


class WakeProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relay: UUID
    mac: str = Field(pattern=r"^(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$")
    broadcast: IPv4Address

    @field_validator("mac")
    @classmethod
    def unicast_mac(cls, value):
        raw = bytes.fromhex(value.replace(":", ""))
        if not any(raw) or raw[0] & 1:
            raise ValueError("Eine gültige Geräte-MAC-Adresse wird benötigt.")
        return value.lower()

    @field_validator("broadcast")
    @classmethod
    def lan_address(cls, value):
        if (
            value.is_unspecified
            or value.is_loopback
            or value.is_multicast
            or value == IPv4Address("255.255.255.255")
        ):
            raise ValueError("Die Broadcast-Adresse des lokalen Netzwerks wird benötigt.")
        return value


def wake_relay(db, identity, user):
    row = db.execute(
        "SELECT id,last_seen>now()-interval '90 seconds' AS online FROM devices WHERE id=%s AND user_id=%s AND NOT revoked AND ARRAY['desktop','wake']::text[] <@ capabilities FOR UPDATE",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(403, "Das sendende Gerät ist nicht für Wake-on-LAN freigegeben.")
    return row


@router.put("/api/devices/{identity}/wake")
def configure_wake(identity: UUID, body: WakeProfile, user=Depends(current_user)):
    if identity == body.relay:
        raise HTTPException(422, "Zum Aufwecken wird ein anderes eingeschaltetes Gerät benötigt.")
    with connection() as db:
        # Consistent owner lock also serializes changes with wake requests.
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        wake_relay(db, body.relay, user)
        target = db.execute(
            "UPDATE devices SET wake_profile=%s WHERE id=%s AND user_id=%s AND NOT revoked RETURNING id,wake_profile",
            (Jsonb(body.model_dump(mode="json")), identity, user["id"]),
        ).fetchone()
        if not target:
            raise HTTPException(404, "Gerät nicht gefunden.")
        return target


@router.delete("/api/devices/{identity}/wake")
def disable_wake(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        db.execute("UPDATE devices SET wake_profile=NULL WHERE id=%s AND user_id=%s", (identity, user["id"]))
    return {"ok": True}


class WakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


@router.post("/api/devices/{identity}/wake")
def wake(identity: UUID, body: WakeRequest, user=Depends(current_user)):
    with connection() as db:
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        previous = db.execute("SELECT * FROM desktop_actions WHERE id=%s", (body.request_id,)).fetchone()
        if previous:
            if previous["user_id"] != user["id"] or previous["wake_target"] != identity:
                raise HTTPException(409, "Diese Anfrage gehört zu einem anderen Ziel.")
            return previous
        target = db.execute(
            "SELECT wake_profile FROM devices WHERE id=%s AND user_id=%s AND NOT revoked",
            (identity, user["id"]),
        ).fetchone()
        if not target or not target["wake_profile"]:
            raise HTTPException(409, "Wake-on-LAN für dieses Gerät zuerst einrichten.")
        profile = WakeProfile.model_validate(target["wake_profile"])
        relay = wake_relay(db, profile.relay, user)
        if not relay["online"]:
            raise HTTPException(409, "Das sendende Gerät ist nicht verbunden.")
        if db.execute(
            "SELECT 1 FROM desktop_actions WHERE user_id=%s AND wake_target=%s AND created>now()-interval '30 seconds'",
            (user["id"], identity),
        ).fetchone():
            raise HTTPException(429, "Bitte vor dem nächsten Weckversuch 30 Sekunden warten.")
        if (
            db.execute(
                "SELECT count(*) AS n FROM desktop_actions WHERE device_id=%s AND state='pending' AND expires>now()",
                (profile.relay,),
            ).fetchone()["n"]
            >= 5
        ):
            raise HTTPException(429, "Es warten bereits fünf Desktop-Anfragen.")
        return db.execute(
            "INSERT INTO desktop_actions(id,user_id,device_id,app,wake_target,wake_profile) VALUES(%s,%s,%s,'wake',%s,%s) RETURNING *",
            (body.request_id, user["id"], profile.relay, identity, Jsonb(profile.model_dump(mode="json"))),
        ).fetchone()
