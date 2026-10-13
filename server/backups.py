"""Authenticate every restic request; never accept client-selected filesystem paths."""

import base64
import binascii
import os
import re
from uuid import UUID
import httpx
from fastapi import APIRouter, Request, HTTPException
from starlette.responses import StreamingResponse
from .devices import token_user

router = APIRouter()
# restic REST objects are fixed kinds and hex IDs. Directory listing and repository init are explicit.
OBJECT = re.compile(r"^(?:config|(?:data|index|keys|locks|snapshots)(?:/[a-f0-9]{64})?/?)?$")
LOCK_UPLOAD = re.compile(r"/backup/[0-9a-f-]{36}/locks/[a-f0-9]{64}")


@router.api_route("/backup/{device}/{path:path}", methods=["GET", "HEAD", "POST", "DELETE"])
async def proxy(device: UUID, path: str, request: Request):
    scheme, _, encoded = request.headers.get("Authorization", "").partition(" ")
    try:
        if scheme.lower() != "basic":
            raise ValueError()
        username, token = base64.b64decode(encoded, validate=True).decode().split(":", 1)
        if username != str(device):
            raise ValueError()
    except (ValueError, UnicodeError, binascii.Error):
        raise HTTPException(
            401, "Sicherungszugang fehlt.", headers={"WWW-Authenticate": 'Basic realm="Lumen Backup"'}
        ) from None
    recovery = False
    try:
        user = token_user(token, backup=True)
    except HTTPException as error:
        if error.status_code != 401:
            raise
        from .backup_recovery import recovery_user

        user = recovery_user(token, device)
        recovery = True
    if user["device_id"] != device:
        raise HTTPException(403, "Falsches Sicherungsziel.")
    if not OBJECT.fullmatch(path):
        raise HTTPException(400, "Ungültiger Repository-Pfad.")
    max_size = 4096 if path.startswith("locks/") else 128 * 1024**2
    if request.method == "DELETE" and not re.fullmatch(r"locks/[a-f0-9]{64}", path):
        raise HTTPException(403, "Sicherungen sind gegen Löschen geschützt.")
    if recovery and request.method not in ("GET", "HEAD") and not re.fullmatch(r"locks/[a-f0-9]{64}", path):
        raise HTTPException(403, "Wiederherstellungszugang ist nur lesend.")
    params = dict(request.query_params)
    if params and not (params == {"create": "true"} and path == "" and request.method == "POST"):
        raise HTTPException(400, "Ungültige Sicherungsanfrage.")
    from .db import connection
    from .storage import target, dedicated
    from starlette.concurrency import run_in_threadpool

    with connection() as db:
        placement = db.execute("SELECT backup_target FROM devices WHERE id=%s", (device,)).fetchone()
    destination = target(placement["backup_target"])
    if destination["kind"] == "rest" and request.method == "POST" and params == {"create": "true"}:
        # Repin only a repository that has never been initialized. Existing backups stay readable.
        candidate = dedicated(target(category="backup"))
        async with httpx.AsyncClient(timeout=10) as check:
            try:
                response = await check.get(
                    os.getenv("LUMEN_REST_URL", "http://127.0.0.1:18673").rstrip("/")
                    + f"/{user['id']}/{device}/config"
                )
            except httpx.HTTPError:
                raise HTTPException(503, "Bisheriges Sicherungsziel konnte nicht geprüft werden.") from None
        if response.status_code != 404:
            raise HTTPException(
                409,
                "Bisherige Sicherungen bleiben am alten Ziel. Eine Übertragung muss zuerst eingerichtet werden.",
            )
        with connection() as db:
            db.execute(
                "UPDATE devices SET backup_target=%s WHERE id=%s AND backup_target=%s",
                (candidate["id"], device, destination["id"]),
            )
            destination = target(
                db.execute("SELECT backup_target FROM devices WHERE id=%s", (device,)).fetchone()[
                    "backup_target"
                ]
            )
    if request.method == "POST" and not re.fullmatch(r"locks/[a-f0-9]{64}", path):
        dedicated(destination)
    if destination["kind"] != "rest":
        import tempfile
        from .storage_backups import request as storage_request
        from .backup_status import transfer_status

        try:
            with tempfile.SpooledTemporaryFile(max_size=1024**2) as body:
                count = 0
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > max_size:
                        raise HTTPException(413, "Sicherungsblock überschreitet das Größenlimit.")
                    body.write(chunk)
                response = await run_in_threadpool(
                    storage_request,
                    destination,
                    device,
                    user["id"],
                    request.method,
                    path,
                    params,
                    request.headers,
                    body,
                    recovery=recovery,
                )
            if not recovery:
                transfer_status(device, "")
            return response
        except HTTPException as error:
            if not recovery and error.status_code in (413, 507, 503):
                transfer_status(device, "quota" if error.status_code in (413, 507) else "unavailable")
            raise
    client = httpx.AsyncClient(base_url=os.getenv("LUMEN_REST_URL", "http://127.0.0.1:18673"), timeout=180)

    async def limited_body():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > max_size:
                raise HTTPException(413, "Sicherungsblock überschreitet das Größenlimit.")
            yield chunk

    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() in ("content-type", "accept", "content-length", "range")
    }
    try:
        req = client.build_request(
            request.method,
            f"/{user['id']}/{device}/{path}",
            params=params,
            headers=headers,
            content=limited_body(),
        )
        response = await client.send(req, stream=True)
    except HTTPException as error:
        await client.aclose()
        if not recovery and error.status_code == 413:
            from .backup_status import transfer_status

            transfer_status(device, "quota")
        raise
    except Exception:
        await client.aclose()
        if not recovery:
            from .backup_status import transfer_status

            transfer_status(device, "unavailable")
        raise HTTPException(502, "Sicherungsdienst nicht erreichbar.") from None
    if not recovery:
        from .backup_status import transfer_status

        transfer_status(
            device,
            "quota"
            if response.status_code in (413, 507)
            else "storage"
            if response.status_code >= 500
            else "",
        )

    async def stream():
        try:
            async for chunk in response.aiter_raw():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    return StreamingResponse(
        stream(),
        status_code=response.status_code,
        headers={
            k: v
            for k, v in response.headers.items()
            if k in ("content-type", "content-length", "content-range", "accept-ranges")
        },
    )
