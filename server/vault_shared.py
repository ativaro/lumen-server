"""Explicit shared KDBX access. Secrets never pass through server-side decryption."""

from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from .mobile_devices import lock
from .vault_sync import FIELDS, MAX_FILE
from . import vault_storage
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/api/vault/shared")


class NewVault(BaseModel):
    title: str = Field(min_length=1, max_length=100)


class Member(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    role: Literal["reader", "editor"] = "reader"


def access(db, identity, user, roles=("owner", "editor", "reader")):
    lock(db, user, 'vault_sync')
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("shared-vault:" + str(identity),))
    lock(db, user, 'vault_sync')
    row = db.execute(
        "SELECT *,lumen_vault_role(id) AS role FROM shared_vaults WHERE id=%s", (identity,)
    ).fetchone()
    if not row:
        raise HTTPException(404, "Tresor nicht gefunden.")
    if row["role"] not in roles:
        raise HTTPException(403, "Diese Tresorfreigabe erlaubt die Aktion nicht.")
    return row


@router.get("")
def vaults(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        return db.execute(
            "SELECT id,title,epoch,lumen_vault_role(id) AS role FROM shared_vaults ORDER BY created,id LIMIT 100"
        ).fetchall()


@router.post("")
def create(body: NewVault, user=Depends(current_user)):
    vault_storage.destination()
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("shared-vault-owner:" + str(user["id"]),)
        )
        if (
            db.execute("SELECT count(*) n FROM shared_vaults WHERE owner_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            >= 20
        ):
            raise HTTPException(413, "Maximal 20 gemeinsame Tresore.")
        row = db.execute(
            "INSERT INTO shared_vaults(id,owner_id,title) VALUES(%s,%s,%s) RETURNING id,title,epoch,'owner' AS role",
            (uuid4(), user["id"], body.title.strip() or "Tresor"),
        ).fetchone()
        lock(db, user, 'vault_sync')
        return row


@router.get("/{identity}/members")
def members(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        access(db, identity, user)
        return db.execute(
            "SELECT user_id,name,role FROM vault_members WHERE vault_id=%s ORDER BY name,user_id", (identity,)
        ).fetchall()


@router.post("/{identity}/members")
def add_member(identity: UUID, body: Member, user=Depends(current_user)):
    with connection(user["id"]) as db:
        vault = access(db, identity, user, ("owner",))
        if (
            db.execute("SELECT count(*) n FROM vault_members WHERE vault_id=%s", (identity,)).fetchone()["n"]
            >= 50
        ):
            raise HTTPException(413, "Maximal 50 Tresormitglieder.")
        # Exact account lookup only after owner authorization, never a public directory.
        with connection() as lookup:
            person = lookup.execute(
                "SELECT id,name FROM users WHERE email=%s AND active", (body.email.lower(),)
            ).fetchone()
        if not person or person["id"] == vault["owner_id"]:
            raise HTTPException(400, "Aktives anderes Lumen-Konto erforderlich.")
        lock(db, user, 'vault_sync')
        db.execute(
            "INSERT INTO vault_members VALUES(%s,%s,%s,%s) ON CONFLICT(vault_id,user_id) DO UPDATE SET role=excluded.role,name=excluded.name",
            (identity, person["id"], person["name"], body.role),
        )
        lock(db, user, 'vault_sync')
    return {"ok": True}


@router.get("/{identity}/versions")
def versions(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        access(db, identity, user)
        return db.execute(
            "SELECT "
            + FIELDS
            + ",epoch FROM shared_vault_versions WHERE vault_id=%s ORDER BY created DESC,id LIMIT 200",
            (identity,),
        ).fetchall()


@router.get("/{identity}/versions/{version}/content")
def content(identity: UUID, version: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        access(db, identity, user)
    return vault_storage.download("shared_vault_versions", version, user, vault=identity)


@router.post("/{identity}/versions/{version}")
async def upload(
    identity: UUID,
    version: UUID,
    request: Request,
    epoch: int,
    expected: UUID | None = None,
    revoke: UUID | None = None,
    user=Depends(current_user),
):
    with connection(user["id"]) as db:
        access(db, identity, user, ("owner",) if revoke else ("owner", "editor"))
    async with vault_storage.upload_body(request, MAX_FILE) as (body, size, digest):
        return await run_in_threadpool(
            persist_version, identity, version, body, size, digest, epoch, expected, revoke, user
        )


def persist_version(identity, version, body, size, digest, epoch, expected, revoke, user):
    with connection(user["id"]) as db:
        vault = access(db, identity, user, ("owner",) if revoke else ("owner", "editor"))
        old = db.execute(
            "SELECT " + FIELDS + ",epoch FROM shared_vault_versions WHERE vault_id=%s AND id=%s",
            (identity, version),
        ).fetchone()
        head = db.execute(
            "SELECT " + FIELDS + ",epoch FROM shared_vault_versions WHERE vault_id=%s AND current",
            (identity,),
        ).fetchone()
        if old:
            if old["sha256"] != digest or old["parent"] != expected or old["epoch"] != epoch + bool(revoke):
                raise HTTPException(409, "Uploadkennung bereits anders verwendet.")
            return dict(version=old, head=head, applied=old["current"])
        if vault["epoch"] != epoch:
            raise HTTPException(409, "Tresorschlüssel wurde geändert. Bitte neu entsperren.")
        quota = db.execute(
            "SELECT count(*) n,coalesce(sum(size),0) size FROM shared_vault_versions WHERE vault_id=%s",
            (identity,),
        ).fetchone()
        if quota["n"] >= 200 or quota["size"] + size > 512 * 1024**2:
            raise HTTPException(413, "Tresorspeicher voll. Frühere Fassungen prüfen und gezielt entfernen.")
        applied = expected == (head["id"] if head else None)
        if revoke:
            if not applied or not head:
                raise HTTPException(409, "Tresor inzwischen geändert. Vor dem Entzug erneut abgleichen.")
            if digest == head["sha256"]:
                raise HTTPException(422, "Vor dem Entzug ist eine neue Verschlüsselung erforderlich.")
            removed = db.execute(
                "DELETE FROM vault_members WHERE vault_id=%s AND user_id=%s RETURNING user_id",
                (identity, revoke),
            ).fetchone()
            if not removed:
                raise HTTPException(404, "Tresormitglied nicht gefunden.")
            db.execute("UPDATE shared_vaults SET epoch=epoch+1 WHERE id=%s", (identity,))
            epoch += 1
        with vault_storage.store(body, db) as (destination, key):
            lock(db, user, 'vault_sync')
            if applied:
                db.execute(
                    "UPDATE shared_vault_versions SET current=false WHERE vault_id=%s AND current", (identity,)
                )
            row = db.execute(
                "INSERT INTO shared_vault_versions(id,vault_id,epoch,parent,current,sha256,storage_target,object_key,size) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING "
                + FIELDS
                + ",epoch",
                (version, identity, epoch, expected, applied, digest, destination, key, size),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Uploadkennung nicht verfügbar.")
            lock(db, user, 'vault_sync')
            return dict(version=row, head=row if applied else head, applied=applied)


@router.delete("/{identity}/versions/{version}")
def remove(identity: UUID, version: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        access(db, identity, user, ("owner",))
        row = db.execute(
            "SELECT current,storage_target,object_key FROM shared_vault_versions WHERE vault_id=%s AND id=%s",
            (identity, version),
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
        db.execute("DELETE FROM shared_vault_versions WHERE vault_id=%s AND id=%s", (identity, version))
        lock(db, user, 'vault_sync')
    return {"ok": True}
