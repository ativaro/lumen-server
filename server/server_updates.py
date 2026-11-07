"""Admin-only bridge to the isolated Rust updater; no engine or registry credentials."""

import asyncio
import json
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .auth import admin_user

router = APIRouter(prefix="/api/server-updates")
PROTOCOL = 1


def socket_path():
    return Path(os.getenv("LUMEN_UPDATER_SOCKET", "/run/lumen-updater/control.sock"))


def maintenance():
    return socket_path().with_name("maintenance").exists()


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["check", "download", "install", "rollback"]
    sequence: int | None = Field(default=None, ge=1, le=2**63 - 1, strict=True)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["notify", "download", "automatic"]
    hour: int = Field(ge=0, le=23, strict=True)


async def exchange(body):
    writer = None
    try:
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_unix_connection(str(socket_path()), limit=262144)
            writer.write(json.dumps(body).encode() + b"\n")
            await writer.drain()
            result = json.loads(await reader.readline())
        if result.get("ok") is not True:
            raise HTTPException(409, result.get("error", "Der Updater hat den Auftrag abgewiesen."))
        return result["data"]
    except (OSError, TimeoutError, ValueError, KeyError):
        raise HTTPException(503, "Update-Dienst ist nicht erreichbar. Host-Einrichtung prüfen.") from None
    finally:
        if writer:
            writer.close()
            await writer.wait_closed()


@router.get("")
async def status(user=Depends(admin_user)):
    if not socket_path().exists():
        return {
            "available": False,
            "manager": os.getenv("LUMEN_DEPLOYMENT_MANAGER", "docker"),
        }
    return await exchange({"action": "status"})


@router.post("")
async def action(body: Action, user=Depends(admin_user)):
    if (body.action in ("install", "rollback")) != (body.sequence is not None):
        raise HTTPException(422, "Installation und Rückwechsel benötigen die gewählte Versionsnummer.")
    return await exchange(body.model_dump(exclude_none=True))


@router.put("/policy")
async def policy(body: Policy, user=Depends(admin_user)):
    return await exchange({"action": "policy", **body.model_dump()})


async def notify_administrators():
    """Use the existing durable inbox and its delivery preferences, once per release."""
    if not socket_path().exists():
        return
    try:
        status = await exchange({"action": "status"})
    except HTTPException:
        return
    from .content import personal_owner
    from .db import connection
    from .notifications import publish

    candidate, current = status.get("candidate"), status.get("current")
    if not candidate:
        return
    key = "server-update:" + str(candidate["sequence"])
    with connection() as db:
        for user in db.execute("SELECT id FROM users WHERE admin AND active").fetchall():
            db.execute("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=%s AND source_key LIKE 'server-update:%%' AND source_key!=%s AND NOT resolved", (user["id"], key))
            if current and current["sequence"] == candidate["sequence"]:
                db.execute("UPDATE notifications SET resolved=true,read=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=%s AND source_key=%s AND NOT resolved", (user["id"], key))
                continue
            held = status.get("held_sequence") == candidate["sequence"]
            publish(db, user["id"], personal_owner(user),
                    ("Update angehalten: " if held else "Neue Lumen-Version: ") + candidate["version"],
                    "Details unter Einstellungen → Server → Updates. " + (
                        "Der bisherige Stand bleibt aktiv; diese Version wird nicht automatisch erneut installiert."
                        if held else "Vor der Installation werden Daten und Schlüssel gesichert."),
                    kind="problem" if held else "message", key=key, attention=held)
