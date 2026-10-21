"""Opaque vault objects, bounded transfer buffers and explicit verified migration."""

import hashlib
import os
import tempfile
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from starlette.responses import StreamingResponse
from starlette.background import BackgroundTask
from .auth import current_user, admin_user
from .db import connection
from .mobile_devices import lock
from .storage import Objects, target, dedicated, capacity, storage_errors, _register_publication, _publication_lock

router = APIRouter(prefix="/api/vault/storage")
TABLES = ("vault_versions", "shared_vault_versions")


def destination():
    return dedicated(target(category="vault"))


@asynccontextmanager
async def upload_body(request, maximum):
    destination()  # Fail before receiving the body when no safe destination exists.
    with connection() as slot, tempfile.TemporaryFile() as body, storage_errors():
        if not slot.execute("SELECT pg_try_advisory_xact_lock(86249061) ok").fetchone()["ok"]:
            raise HTTPException(503, "Eine Tresorübertragung läuft bereits. Bitte erneut versuchen.")
        # Bounded tmpfs buffer; no 64 MiB bytearray or concurrent unbounded transfers.
        stats = os.fstatvfs(body.fileno())
        if stats.f_bavail * stats.f_frsize < maximum * 2 + 8 * 1024**2:
            raise HTTPException(507, "Nicht genügend temporärer Speicher für die Tresorübertragung.")
        size = 0
        digest = hashlib.sha256()
        async for chunk in request.stream():
            size += len(chunk)
            if size > maximum:
                raise HTTPException(413, "Maximal 64 MiB pro Tresorfassung.")
            body.write(chunk)
            digest.update(chunk)
        body.seek(0)
        prefix = body.read(12)
        body.seek(0)
        if (
            len(prefix) != 12
            or prefix[:8] != bytes.fromhex("03d9a29a67fb4bb5")
            or prefix[8:] not in (bytes.fromhex("00000400"), bytes.fromhex("01000400"))
        ):
            raise HTTPException(422, "Eine verschlüsselte KDBX4-Datei wird benötigt.")
        yield body, size, digest.hexdigest()


@contextmanager
def store(body, transaction):
    row = destination()
    key = "vault-" + uuid4().hex
    with connection() as marker, marker.transaction():
        _register_publication(marker, row['id'], key)
    with _publication_lock(transaction, row['id'], key):
        Objects(row).put(key, body)
        yield row['id'], key
        transaction.execute('RESET ROLE')
        if not transaction.execute(
            'SELECT 1 FROM vault_versions WHERE storage_target=%s AND object_key=%s '
            'UNION ALL SELECT 1 FROM shared_vault_versions WHERE storage_target=%s AND object_key=%s',
            (row['id'], key, row['id'], key),
        ).fetchone():
            raise RuntimeError('Die Tresorfassung wurde nicht veröffentlicht.')
        transaction.execute('DELETE FROM storage_gc WHERE target_id=%s AND key=%s', (row['id'], key))


def download(table, identity, user, vault=None):
    assert table in TABLES
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        row = db.execute(
            "SELECT storage_target,object_key,size,sha256 FROM "
            + table
            + " WHERE id=%s"
            + (" AND vault_id=%s" if vault else ""),
            (identity, vault) if vault else (identity,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Tresorfassung nicht gefunden.")
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": 'attachment; filename="vault.kdbx"',
        "Content-Length": str(row["size"]),
    }
    if row["storage_target"]:
        stream = Objects(target(row["storage_target"])).open(row["object_key"])

        def chunks():
            try:
                while chunk := stream.read(65536):
                    yield chunk
            finally:
                stream.close()

        return StreamingResponse(
            chunks(),
            media_type="application/octet-stream",
            headers=headers,
            background=BackgroundTask(stream.close),
        )

    # Keep the legacy row locked during export so a concurrent migration cannot clear it.
    def legacy():
        with connection(user["id"]) as db:
            lock(db, user, 'vault_sync')
            current = db.execute(
                "SELECT storage_target,object_key FROM " + table + " WHERE id=%s FOR SHARE", (identity,)
            ).fetchone()
            if current and current["storage_target"]:
                with Objects(target(current["storage_target"])).open(current["object_key"]) as stream:
                    while chunk := stream.read(65536):
                        yield chunk
                return
            for offset in range(0, row["size"], 65536):
                data = db.execute(
                    "SELECT substring(data from %s for 65536) AS chunk FROM " + table + " WHERE id=%s",
                    (offset + 1, identity),
                ).fetchone()
                if not data or data["chunk"] is None:
                    raise RuntimeError("Legacy version changed; retry download")
                yield bytes(data["chunk"])

    return StreamingResponse(legacy(), media_type="application/octet-stream", headers=headers)


@router.get("")
def status(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        legacy = sum(
            db.execute("SELECT count(*) n FROM " + table + " WHERE data IS NOT NULL").fetchone()["n"]
            for table in TABLES
        )
    try:
        row = destination()
        state = capacity(row)
        return dict(
            ready=state["state"] != "full",
            configured=True,
            state=state["state"],
            name=row["name"],
            legacy=legacy,
            admin=user["admin"],
        )
    except HTTPException as error:
        return dict(
            ready=False,
            configured=False,
            state="setup",
            message=error.detail,
            legacy=legacy,
            admin=user["admin"],
        )


@router.post("/migrate/{kind}/{identity}")
def migrate_version(kind: str, identity: UUID, user=Depends(admin_user)):
    table = {"personal": "vault_versions", "shared": "shared_vault_versions"}.get(kind)
    if not table:
        raise HTTPException(404, "Tresorfassung nicht gefunden.")
    row = destination()
    with connection() as db, tempfile.TemporaryFile() as body:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86249061) ok").fetchone()["ok"]:
            raise HTTPException(503, "Eine Tresorübertragung läuft bereits. Bitte erneut versuchen.")
        record = db.execute(
            "SELECT id,size,sha256,storage_target FROM " + table + " WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not record:
            raise HTTPException(404, "Tresorfassung nicht gefunden.")
        if record["storage_target"]:
            return {"ok": True, "already": True}
        stats = os.fstatvfs(body.fileno())
        if stats.f_bavail * stats.f_frsize < record["size"] * 2 + 8 * 1024**2:
            raise HTTPException(507, "Nicht genügend temporärer Speicher für die Tresorübertragung.")
        for offset in range(0, record["size"], 65536):
            piece = db.execute(
                "SELECT substring(data from %s for 65536) chunk FROM " + table + " WHERE id=%s",
                (offset + 1, identity),
            ).fetchone()["chunk"]
            body.write(piece)
        body.seek(0)
        if hashlib.file_digest(body, "sha256").hexdigest() != record["sha256"]:
            raise HTTPException(409, "Quellfassung beschädigt. Keine Daten entfernt.")
        body.seek(0)
        key = "vault-migrate-" + str(identity)
        store = Objects(row)
        store.put(key, body)
        with store.open(key) as check:
            if hashlib.file_digest(check, "sha256").hexdigest() != record["sha256"]:
                raise HTTPException(503, "Übertragung nicht bestätigt. Quellfassung bleibt erhalten.")
        db.execute(
            "UPDATE " + table + " SET storage_target=%s,object_key=%s,data=NULL WHERE id=%s",
            (row["id"], key, identity),
        )
    return {"ok": True}


@router.get("/migration")
def migration(user=Depends(admin_user)):
    with connection() as db:
        return [
            dict(kind=kind, **r)
            for kind, table in [("personal", TABLES[0]), ("shared", TABLES[1])]
            for r in db.execute(
                "SELECT id,size,created FROM " + table + " WHERE data IS NOT NULL ORDER BY created LIMIT 200"
            )
        ]
