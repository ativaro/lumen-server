"""Restic REST v1/v2 over configured object stores; same append-only policy as rest-server."""

import hashlib
import os
import re
from fastapi import HTTPException
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from .db import connection
from .storage import Objects


def request(row, device, owner, method, path, query, headers, body, *, recovery=False):
    store = Objects(row)
    key = f"backups/{owner}/{device}/{path}"
    with connection() as db:
        if method in ("POST", "DELETE"):
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("backup:" + str(device),))
            current = db.execute(
                "SELECT revoked,backup_disposition FROM devices WHERE id=%s AND user_id=%s FOR SHARE",
                (device, owner),
            ).fetchone()
            if not current or current["backup_disposition"] == "delete" or current["revoked"] and not recovery:
                raise HTTPException(403, "Sicherungszugriff beendet.")
        if method == "POST" and not path and query == {"create": "true"}:
            return Response(status_code=200)
        if method == "GET" and path.rstrip("/") in ("data", "index", "keys", "locks", "snapshots"):
            rows = db.execute(
                "SELECT split_part(path,'/',2) AS name,size FROM storage_backup_objects WHERE device_id=%s AND path LIKE %s ORDER BY path",
                (device, path.rstrip("/") + "/%"),
            ).fetchall()
            v2 = "application/vnd.x.restic.rest.v2" in headers.get("accept", "")
            return JSONResponse(
                rows if v2 else [r["name"] for r in rows],
                media_type="application/vnd.x.restic.rest.v2" if v2 else "application/vnd.x.restic.rest.v1",
            )
        if path != "config" and not re.fullmatch(r"(?:data|index|keys|locks|snapshots)/[a-f0-9]{64}", path):
            raise HTTPException(400, "Ungültiger Sicherungsblock.")
        existing = db.execute(
            "SELECT size,sha256 FROM storage_backup_objects WHERE device_id=%s AND path=%s", (device, path)
        ).fetchone()
        if method == "POST":
            if existing:
                raise HTTPException(409, "Sicherungsblöcke dürfen nicht überschrieben werden.")
            size = body.seek(0, 2)
            body.seek(0)
            digest = hashlib.file_digest(body, "sha256").hexdigest()
            # sum under the repository lock; cache usage if large repositories make this costly.
            used = db.execute(
                "SELECT coalesce(sum(size),0) AS n FROM storage_backup_objects WHERE device_id=%s", (device,)
            ).fetchone()["n"]
            if used + size > int(os.getenv("LUMEN_BACKUP_QUOTA_BYTES", str(100 * 1024**3))):
                raise HTTPException(507, "Speicherlimit der Sicherung erreicht.")
            store.put(key, body)
            db.execute(
                "INSERT INTO storage_backup_objects(device_id,path,size,sha256) VALUES (%s,%s,%s,%s)",
                (device, path, size, digest),
            )
            return Response(status_code=200)
        if not existing:
            raise HTTPException(404, "Sicherungsblock nicht gefunden.")
        if method == "DELETE":
            # Defense in depth: recovery and ordinary clients may delete lock objects only.
            if not path.startswith("locks/"):
                raise HTTPException(403, "Sicherungen sind gegen Löschen geschützt.")
            store.delete(key)
            db.execute("DELETE FROM storage_backup_objects WHERE device_id=%s AND path=%s", (device, path))
            return Response(status_code=200)
    size = existing["size"]
    response_headers = {"Content-Length": str(size), "Accept-Ranges": "bytes"}
    if method == "HEAD":
        return Response(headers=response_headers)
    start, end, status = 0, size - 1, 200
    if headers.get("range"):
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", headers["range"])
        if not match or not any(match.groups()):
            raise HTTPException(416, "Ungültiger Byte-Bereich.", headers={"Content-Range": f"bytes */{size}"})
        left, right = match.groups()
        start = int(left) if left else max(0, size - int(right))
        end = min(int(right), size - 1) if left and right else size - 1
        if start > end or start >= size:
            raise HTTPException(416, "Ungültiger Byte-Bereich.", headers={"Content-Range": f"bytes */{size}"})
        status = 206
        response_headers.update(
            {"Content-Length": str(end - start + 1), "Content-Range": f"bytes {start}-{end}/{size}"}
        )
    source = store.open(key)
    source.seek(start)

    def chunks():
        try:
            remaining = end - start + 1
            while remaining > 0:
                chunk = source.read(min(128 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            source.close()

    return StreamingResponse(
        chunks(),
        status_code=status,
        headers=response_headers,
        media_type="application/octet-stream",
        background=BackgroundTask(source.close),
    )
