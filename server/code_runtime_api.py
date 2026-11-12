"""Authenticated project operations; the runtime never receives a user session."""
from uuid import UUID
from contextlib import ExitStack
import asyncio
import time
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .devices import device_user
from .code_project_access import authorized
from .code_runtime_client import endpoint, request as runtime
from .code_native_turns import Turn
from .code_runtime_auth import token as runtime_token

router = APIRouter(prefix='/api/code-library')


def principal(request: Request):
    return device_user(request) if request.url.path.startswith('/bridge/') else current_user(request)


async def retain_authority(authority, context):
    pending=asyncio.create_task(asyncio.to_thread(authority.enter_context,context))
    try:
        return await asyncio.shield(pending)
    except BaseException:
        def release(completed):
            try:completed.result()
            except BaseException:pass
            try:authority.close()
            except BaseException:pass
        # Cancellation cannot abandon a transaction whose thread acquires its lock later.
        pending.add_done_callback(release)
        raise


@router.get('/{identity}/runtime/models')
def project_models(identity: UUID, user=Depends(principal)):
    from .engine import load_config, models, anonymous_opencode
    with authorized(identity,user,lock=False):pass
    config=load_config(user['id'])
    provider=config.get('provider') or (config.get('model') or '').split('/',1)[0]
    items=[row for row in models(user=user) if row['id'].split('/',1)[0]==provider]
    with authorized(identity,user,lock=False):
        return {'selected':'' if anonymous_opencode(config) else config.get('model',''),'provider':provider,'items':items}


class Fork(BaseModel):
    model_config=ConfigDict(extra='forbid')
    title: str=Field(min_length=1,max_length=160)
    branch: str=Field(min_length=1,max_length=200,pattern=r'^[^\s-][^\s]*$')
    operation_id: UUID


@router.post('/{identity}/runtime/fork')
def fork_project(identity: UUID, body: Fork, user=Depends(principal)):
    from uuid import uuid5
    from .code_library import Entry, insert_entry, public
    from .mobile_devices import lock
    target=uuid5(user['id'],'code-fork:'+str(body.operation_id))
    if target==identity:raise HTTPException(409,'Die Zielkopie muss unabhängig sein.')
    with authorized(identity,user,lock=False) as (db,source):
        lock(db,user,'code')
        count=db.execute("SELECT count(*) n FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE t.actor_id=%s AND t.state IN ('queued','running','waiting_approval')",(user['id'],)).fetchone()['n']
        if count>=4:raise HTTPException(409,'Es laufen bereits vier Code-Aufträge. Bitte einen davon beenden.')
        row=insert_entry(db,Entry(kind='code',title=body.title,project_id=source['project_id']),user,target)
        result=runtime(user['id'],identity,'POST','fork',{'other':str(target),'branch':body.branch})
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s) ON CONFLICT(entry_id) DO NOTHING',(target,user['id'],result['head']))
        return public(row)


@router.post('/{identity}/runtime/turns')
def start_turn(identity: UUID, body: Turn, user=Depends(principal)):
    from .code_native_turns import start
    return start(identity, body, user)


bridge = APIRouter()


@bridge.post('/bridge/code-library/{identity}/runtime/import')
async def import_folder(identity: UUID, revision: int, request: Request, user=Depends(device_user)):
    def inspect():
        with authorized(identity, user, revision=revision) as (db, _):
            if db.execute('SELECT 1 FROM code_native_projects WHERE entry_id=%s', (identity,)).fetchone():
                raise HTTPException(409, 'Dieser Projektordner wurde bereits angelegt. Vorhandene Dateien werden nicht ersetzt.')
    def check():
        with authorized(identity,user,revision=revision):pass
    await asyncio.to_thread(inspect)
    authority = ExitStack()
    final = []
    async def incoming():
        checked = time.monotonic()
        async for chunk in request.stream():
            if time.monotonic() - checked >= 1:
                await asyncio.to_thread(check)
                checked = time.monotonic()
            yield chunk
        final.append(await retain_authority(authority,authorized(identity, user, revision=revision)))
    token = runtime_token()
    if len(token) < 32:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.')
    try:
        async with httpx.AsyncClient(base_url='http://127.0.0.1:8033', timeout=None) as http:
            response = await http.post(endpoint(user['id'], identity, 'import'), content=incoming(),
                                       headers={'Authorization': 'Bearer ' + token})
            value = response.json()
            if not response.is_success:
                raise HTTPException(response.status_code, value.get('detail', 'Ordnerimport fehlgeschlagen.'))
            db, _ = final[0]
            db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)',
                       (identity, user['id'], value['head']))
            return value
    finally:
        # Complete/release the already acquired writer without queuing behind lock waiters.
        authority.close()


for route in router.routes:
    bridge.add_api_route(route.path.replace('/api/', '/bridge/', 1), route.endpoint, methods=list(route.methods))
