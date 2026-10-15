"""Durable account events. Every fetch rechecks membership and session revocation."""

import asyncio
import json
from fastapi import APIRouter, Depends, Request, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from starlette.responses import StreamingResponse
from .auth import current_user
from .content import events

router = APIRouter(prefix="/api")


@router.get("/events/stream")
def stream(
    request: Request, after: int = Query(default=0, ge=0), user=Depends(current_user)
):
    try:
        cursor = max(after, int(request.headers.get("Last-Event-ID", "0")))
        if cursor < 0:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Ungültiger Ereigniscursor.") from None

    async def generate():
        nonlocal cursor
        while not await request.is_disconnected():
            try:
                current = await asyncio.to_thread(current_user, request)
                rows = await asyncio.to_thread(events, after=cursor, user=current)
            except HTTPException:
                yield "event: revoked\ndata: {}\n\n"
                return
            for row in rows:
                cursor = row["id"]
                yield f"id: {cursor}\ndata: " + json.dumps(jsonable_encoder(row)) + "\n\n"
            if not rows:
                yield ": keepalive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
