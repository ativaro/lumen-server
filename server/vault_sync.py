"""Opaque, private KDBX versions. Native clients and browser workers authenticate/decrypt them."""

from uuid import UUID
from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, HTTPException, Request
from .db import connection
from .devices import device_user, require
from .auth import current_user
from .mobile_devices import lock
from . import vault_storage

router = APIRouter(prefix="/bridge/vault")
browser = APIRouter(prefix="/api/vault/personal/versions")
MAX_FILE = 64 * 1024**2
FIELDS = "id,parent,current,sha256,size,created"


def locked(db, user):
    from .mobile_devices import lock as lock_mobile
    lock_mobile(db, user, "vault_sync")
    if "device_id" in user:
        require(user, "vault_sync")
    # serialize one personal vault per user; split by vault ID if multi-vault is added.
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("vault:" + str(user["id"]),))
    lock(db, user, 'vault_sync')


@router.get("")
def versions(user=Depends(device_user)):
    require(user, "vault_sync")
    return list_versions(user)


@browser.get("")
def list_versions(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        return db.execute(
            "SELECT " + FIELDS + " FROM vault_versions ORDER BY created DESC,id LIMIT 200"
        ).fetchall()


@router.get("/{identity}/content")
def download(identity: UUID, user=Depends(device_user)):
    require(user, "vault_sync")
    return get_version(identity, user)


@browser.get("/{identity}/content")
def get_version(identity: UUID, user=Depends(current_user)):
    return vault_storage.download("vault_versions", identity, user)


@router.post("/{identity}")
async def upload(identity: UUID, request: Request, expected: UUID | None = None, user=Depends(device_user)):
    require(user, "vault_sync")
    return await put_version(identity, request, expected, user)


@browser.post("/{identity}")
async def put_version(
    identity: UUID, request: Request, expected: UUID | None = None, user=Depends(current_user)
):
    async with vault_storage.upload_body(request, MAX_FILE) as (body, size, digest):
        return await run_in_threadpool(persist_version, identity, body, size, digest, expected, user)


def persist_version(identity, body, size, digest, expected, user):
    with connection(user["id"]) as db:
        locked(db, user)
        head = db.execute("SELECT " + FIELDS + " FROM vault_versions WHERE current").fetchone()
        old = db.execute("SELECT " + FIELDS + " FROM vault_versions WHERE id=%s", (identity,)).fetchone()
        if old:
            if old["sha256"] != digest or old["parent"] != expected:
                raise HTTPException(409, "Uploadkennung bereits anders verwendet.")
            return dict(version=old, head=head, applied=old["current"])
        quota = db.execute("SELECT count(*) n,coalesce(sum(size),0) size FROM vault_versions").fetchone()
        if quota["n"] >= 200 or quota["size"] + size > 512 * 1024**2:
            raise HTTPException(413, "Tresorspeicher voll. Frühere Fassungen prüfen und gezielt entfernen.")
        applied = expected == (head["id"] if head else None)
        with vault_storage.store(body, db) as (destination, key):
            lock(db, user, 'vault_sync')
            if applied:
                db.execute("UPDATE vault_versions SET current=false WHERE current")
            row = db.execute(
                "INSERT INTO vault_versions(id,user_id,parent,current,sha256,storage_target,object_key,size) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING "
                + FIELDS,
                (identity, user["id"], expected, applied, digest, destination, key, size),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Uploadkennung nicht verfügbar.")
            lock(db, user, 'vault_sync')
            return dict(version=row, head=row if applied else head, applied=applied)


@router.delete("/{identity}")
def remove(identity: UUID, user=Depends(device_user)):
    require(user, "vault_sync")
    return delete_version(identity, user)


@browser.delete("/{identity}")
def delete_version(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        locked(db, user)
        row = db.execute(
            "SELECT current,storage_target,object_key FROM vault_versions WHERE id=%s", (identity,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Tresorfassung nicht gefunden.")
        if row["current"]:
            raise HTTPException(409, "Aktuellen Stand nicht als frühere Fassung löschen.")
        if row["storage_target"]:
            db.execute(
                "INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                (row["storage_target"], row["object_key"]),
            )
        db.execute("DELETE FROM vault_versions WHERE id=%s", (identity,))
        lock(db, user, 'vault_sync')
    return {"ok": True}
