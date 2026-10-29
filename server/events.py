"""Durable account events. Every fetch rechecks membership and session revocation."""

import asyncio
import json
from fastapi import APIRouter, Depends, Request, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from starlette.responses import StreamingResponse
from .auth import current_user
from .content import events
from .db import connection

router = APIRouter(prefix="/api")


@router.get("/events/stream")
def stream(
    request: Request, after: int = Query(default=0, ge=0), tail: bool = False, user=Depends(current_user)
):
    try:
        cursor = max(after, int(request.headers.get("Last-Event-ID", "0")))
        if cursor < 0:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Ungültiger Ereigniscursor.") from None

    if tail and cursor == 0:
        with connection(user["id"]) as db:
            # Wait for authorized writers before taking the live snapshot boundary.
            keys = [str(row['data_owner']) for row in db.execute('SELECT lumen_data_destinations() AS data_owner ORDER BY data_owner').fetchall()]
            keys += ['project:' + str(row['id']) for row in db.execute('SELECT id FROM project_collections ORDER BY id').fetchall()]
            for key in keys:
                db.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))', (key,))
            cursor = db.execute('SELECT coalesce(max(id),0) AS latest FROM events').fetchone()['latest']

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


def mobile_frame(frame):
    data = frame['data']
    cursor = f"id: {data['id']}\n" if 'id' in data else ''
    return cursor + 'event: ' + frame['event'] + '\ndata: ' + json.dumps(data) + '\n\n'


@router.get('/mobile/events/stream')
def mobile_stream(request: Request, after: int = Query(default=0, ge=0, le=9223372036854775807), user=Depends(current_user)):
    from .identity import digest
    from .mobile_events import batch, MAX_CURSOR
    if user.get('device_kind') != 'mobile':
        raise HTTPException(403, 'Dieser Ereigniskanal ist für Lumen Mobile.')
    try:
        header = request.headers.get('Last-Event-ID', '0')
        last = int(header)
        if not 0 <= last <= MAX_CURSOR or len(header) > 19:
            raise ValueError()
        cursor = max(after, last)
        if not 0 <= cursor <= MAX_CURSOR:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, 'Ungültiger Ereigniscursor.') from None
    session_hash = digest(request.cookies.get('lumen_session', ''))

    async def generate():
        nonlocal cursor
        revision = None
        scope = None
        quiet = 0
        while not await request.is_disconnected():
            try:
                result = await asyncio.to_thread(batch, user, cursor, revision, session_hash=session_hash, scope=scope)
            except HTTPException:
                yield mobile_frame(dict(event='revoked', data={}))
                return
            checked = asyncio.get_running_loop().time()
            if revision is None:
                yield mobile_frame(dict(event='ready', data=dict(cursor=cursor, areas=result['areas'])))
            revision, scope = result['revision'], result['scope']
            for frame in result['frames']:
                # Backpressure must not keep an authorized batch alive after withdrawal.
                if asyncio.get_running_loop().time() - checked >= 0.5:
                    break
                if 'id' in frame['data']:
                    cursor = frame['data']['id']
                yield mobile_frame(frame)
                if frame['event'] == 'permissions':
                    return
            quiet = 0 if result['frames'] else quiet + 1
            if quiet >= 15:
                yield ': keepalive\n\n'
                quiet = 0
            await asyncio.sleep(1)

    return StreamingResponse(generate(), media_type='text/event-stream', headers={
        'X-Accel-Buffering': 'no', 'Cache-Control': 'no-store',
    })
