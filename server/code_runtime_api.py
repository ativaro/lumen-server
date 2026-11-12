"""Authenticated project operations; the runtime never receives a user session."""
from typing import Literal
from uuid import UUID
from contextlib import ExitStack
import asyncio
import time
import json
import re
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .devices import device_user
from .code_project_access import authorized, materials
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


class Create(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_revision: int
    remote: str | None = None


class Open(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['plan', 'build'] = 'build'


class Execution(BaseModel):
    model_config = ConfigDict(extra='forbid')
    target: str = Field(pattern=r'^([a-z][a-z0-9-]{0,39})?$')
    mcp: list[str] = Field(default_factory=list, max_length=16)


class GitAction(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: Literal['inspect','branch','review','commit','remote','prepare_push','push','pr_inspect','pr_create'] = 'inspect'
    branch: str = Field(default='', max_length=200)
    base: str = Field(default='', max_length=200)
    expected_head: str = Field(default='', pattern=r'^([0-9a-f]{40}|[0-9a-f]{64})?$')
    tree: str = Field(default='', pattern=r'^([0-9a-f]{40}|[0-9a-f]{64})?$')
    message: str = Field(default='', max_length=4000)
    remote: str = Field(default='', max_length=2048)
    remote_head: str = Field(default='', pattern=r'^([0-9a-f]{40}|[0-9a-f]{64})?$')
    provider: Literal['forgejo','github'] = 'forgejo'
    title: str = Field(default='', max_length=300)
    body: str = Field(default='', max_length=30000)


@router.post('/{identity}/runtime/git')
def git_action(identity: UUID, body: GitAction, user=Depends(principal)):
    with authorized(identity,user) as (db,_):
        if db.execute('''SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
            WHERE n.entry_id=%s AND t.state IN ('queued','running','waiting_approval')''',(identity,)).fetchone():
            raise HTTPException(409,'Bitte den laufenden Code-Auftrag zuerst beenden.')
        return runtime(user['id'],identity,'POST','git',body.model_dump())


@router.get('/{identity}/runtime/execution')
def execution_targets(identity:UUID,user=Depends(principal)):
    with authorized(identity,user,kinds=('code','app'),lock=False):pass
    result=runtime(user['id'],identity,'GET','execution')
    with authorized(identity,user,kinds=('code','app'),lock=False):return result


@router.post('/{identity}/runtime/execution')
def execution(identity: UUID, body: Execution, user=Depends(principal)):
    with authorized(identity,user,kinds=('code','app')) as (db,_):
        if db.execute('''SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s
            AND t.state IN ('queued','running','waiting_approval')''',(identity,)).fetchone():
            raise HTTPException(409,'Bitte den laufenden Code-Auftrag zuerst beenden.')
        return runtime(user['id'],identity,'POST','execution',body.model_dump())


@router.post('/{identity}/runtime/execution/check')
def check_execution(identity: UUID, body: Execution, user=Depends(principal)):
    with authorized(identity,user,kinds=('code','app'),lock=False):pass
    result=runtime(user['id'],identity,'POST','execution-check',{'target':body.target})
    with authorized(identity,user,kinds=('code','app'),lock=False):return result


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
    from .mobile_devices import lock
    from .rust_tools import code_request
    target=uuid5(user['id'],'code-fork:'+str(body.operation_id))
    if target==identity:raise HTTPException(409,'Die Zielkopie muss unabhängig sein.')
    with authorized(identity,user,lock=False) as (db,source):
        lock(db,user,'code')
        count=db.execute("SELECT count(*) n FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE t.actor_id=%s AND t.state IN ('queued','running','waiting_approval')",(user['id'],)).fetchone()['n']
        if count>=4:raise HTTPException(409,'Es laufen bereits vier Code-Aufträge. Bitte einen davon beenden.')
        # The copy is saved by the native Code library owner; this request already rechecked the device.
        row=code_request({'id':user['id']},'POST','/api/code-library',
                         dict(kind='code',title=body.title,project_id=str(source['project_id']) if source['project_id'] else None),entry=target)
        result=runtime(user['id'],identity,'POST','fork',{'other':str(target),'branch':body.branch})
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s) ON CONFLICT(entry_id) DO NOTHING',(target,user['id'],result['head']))
        return row


@router.get('/{identity}/runtime/parallel')
def parallel_projects(identity: UUID, user=Depends(principal)):
    from .code_project_access import entry
    with authorized(identity,user,lock=False):pass
    value=runtime(user['id'],identity,'GET','parallel')
    visible={}
    with authorized(identity,user,lock=False) as (db,_):
        for key in [value['source'],*value['children']]:
            if not key:continue
            try:
                with db.transaction():row=entry(db,UUID(key),user,lock=False)
            except HTTPException:continue
            visible[key]=dict(id=key,title=row['title'])
    return dict(source=visible.get(value['source']),children=[visible[k] for k in value['children'] if k in visible])


class MergeFork(BaseModel):
    model_config=ConfigDict(extra='forbid')
    other: UUID


@router.post('/{identity}/runtime/merge-fork')
def merge_fork(identity: UUID, body: MergeFork, user=Depends(principal)):
    if identity==body.other:raise HTTPException(409,'Bitte eine andere Arbeitskopie wählen.')
    first,second=sorted([identity,body.other],key=str)
    with authorized(first,user) as (db,_), authorized(second,user):
        if db.execute("SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=ANY(%s) AND t.state IN ('queued','running','waiting_approval')",([identity,body.other],)).fetchone():
            raise HTTPException(409,'Bitte laufende Aufträge in beiden Kopien zuerst beenden.')
        return runtime(user['id'],identity,'POST','merge-fork',{'other':str(body.other)})


@router.get('/{identity}/runtime/info')
def info(identity: UUID, user=Depends(principal)):
    with authorized(identity, user, kinds=('code','app')) as (_, entry):
        return {key: entry[key] for key in ('id', 'revision', 'title', 'kind')}


@router.post('/{identity}/runtime/create')
def create(identity: UUID, body: Create, user=Depends(principal)):
    with authorized(identity, user, revision=body.entry_revision) as (db, _):
        existing = db.execute('SELECT head FROM code_native_projects WHERE entry_id=%s', (identity,)).fetchone()
        if existing:
            return existing
        result = runtime(user['id'], identity, 'POST', 'create', {'remote': body.remote})
        db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)',
                   (identity, user['id'], result['head']))
        return result


@router.post('/{identity}/runtime/cancel-git')
def cancel_git(identity:UUID,user=Depends(principal)):
    with authorized(identity,user,lock=False):return runtime(user['id'],identity,'POST','cancel-git',{})


@router.post('/{identity}/runtime/open')
def open_project(identity: UUID, body: Open, user=Depends(principal)):
    with authorized(identity, user):
        pass
    # OpenCode startup callbacks need the same entry; retain no writer across the runtime call.
    result = runtime(user['id'], identity, 'POST', 'open', {'configuration': {
        'permission': {'*': 'allow', 'external_directory': 'deny', 'lumen_*': 'ask'}},
        'mode': body.mode if 'mode' in body.model_fields_set else None, 'passive': True})
    with authorized(identity, user):
        return result


@router.post('/{identity}/runtime/mode')
def mode(identity: UUID, body: Open, user=Depends(principal)):
    with authorized(identity, user) as (db, _):
        if db.execute('''SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s
            AND t.state IN ('queued','running','waiting_approval')''', (identity,)).fetchone():
            raise HTTPException(409, 'Bitte den laufenden Code-Auftrag zuerst beenden.')
        return runtime(user['id'], identity, 'POST', 'open', {'configuration': {
            'permission': {'*': 'allow', 'external_directory': 'deny', 'lumen_*': 'ask'}}, 'mode': body.mode})


@router.post('/{identity}/runtime/turns')
def start_turn(identity: UUID, body: Turn, user=Depends(principal)):
    from .code_native_turns import start
    return start(identity, body, user)


class Conversation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: str = Field(pattern=r'^ses_[a-zA-Z0-9]+$')


@router.post('/{identity}/runtime/turns/stop')
def stop_turns(identity: UUID, body: Conversation, user=Depends(principal)):
    from .jobs import cancel_in_transaction
    with authorized(identity,user) as (db,_):
        materials(db,identity,user,session=body.session_id)
        rows=db.execute("SELECT t.id FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s AND n.session_id=%s AND t.state IN ('queued','running','waiting_approval')",(identity,body.session_id)).fetchall()
        for row in rows:cancel_in_transaction(db,row['id'],user)
        return {'cancelled':len(rows)}


@router.get('/{identity}/runtime/turns')
def turns(identity: UUID, offset: int = 0, user=Depends(principal)):
    if offset < 0:
        raise HTTPException(422, 'Ungültige Verlaufsposition.')
    with authorized(identity, user) as (db, _):
        rows = db.execute('''SELECT n.session_id,n.mode,t.id,t.state,t.created,t.prompt,t.model FROM code_native_turns n
            JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s ORDER BY n.created DESC LIMIT 51 OFFSET %s''',
            (identity, offset)).fetchall()
        return dict(items=rows[:50], next=offset+50 if len(rows)>50 else None)


class Apply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    head: str
    tree: str


@router.post('/{identity}/runtime/apply')
def apply(identity: UUID, body: Apply, user=Depends(principal)):
    with authorized(identity, user) as (db, _):
        project = db.execute('SELECT head FROM code_native_projects WHERE entry_id=%s FOR UPDATE', (identity,)).fetchone()
        if not project or project['head'] != body.head:
            raise HTTPException(409, 'Die gespeicherte Fassung wurde inzwischen geändert. Bitte neu laden.')
        active = db.execute('''SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id
            WHERE n.entry_id=%s AND t.state IN ('queued','running','waiting_approval') LIMIT 1''', (identity,)).fetchone()
        if active:
            raise HTTPException(409, 'Bitte den laufenden Code-Auftrag zuerst beenden.')
        result = runtime(user['id'], identity, 'POST', 'apply', body.model_dump())
        db.execute('''UPDATE code_native_projects SET head=%s,applied_through=(SELECT max(created)
            FROM code_native_turns WHERE entry_id=%s) WHERE entry_id=%s''', (result['head'], identity, identity))
        return result


@router.api_route('/{identity}/runtime/{path:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
async def project_proxy(identity: UUID, path: str, request: Request, user=Depends(principal)):
    root = path.split('/')[0]
    preview = root == 'preview' and request.url.path.startswith('/bridge/') and 'lumen_session' not in request.cookies
    if root not in ('tree', 'file', 'status', 'diff', 'patch', 'engine', 'jobs', 'ports', 'export', 'execution', 'evidence') and not preview:
        raise HTTPException(404, 'Projektfunktion nicht gefunden.')
    if root=='execution' and request.method!='GET':raise HTTPException(405,'Ausführungsziel über die Projekteinstellung ändern.')
    session = None
    if root == 'engine':
        pieces = path.split('/')
        if pieces[1:] != ['session']:
            if len(pieces)<2 or pieces[1] not in ('session','question','permission'):
                raise HTTPException(404,'Diese OpenCode-Funktion gehört nicht zum Gespräch.')
            session = pieces[2] if pieces[1]=='session' and len(pieces)>2 else request.query_params.get('session','')
            if not re.fullmatch(r'ses_[a-zA-Z0-9]+',session):
                raise HTTPException(422,'Bitte ein konkretes OpenCode-Gespräch auswählen.')
    # A model turn always comes from the durable producer and worker, never this proxy.
    if root == 'engine' and request.method != 'GET':
        pieces = path.split('/')
        permitted = path == 'engine/session' and request.method == 'POST'
        permitted |= len(pieces) == 4 and pieces[1] in ('permission', 'question') and pieces[-1] in ('reply', 'reject')
        permitted |= len(pieces) == 4 and pieces[1] == 'session' and pieces[-1] == 'abort'
        if not permitted:
            raise HTTPException(403, 'Diese Änderung gehört zum bestätigten Code-Auftrag.')
    token = runtime_token()
    if len(token) < 32:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.')
    headers = {'Authorization': 'Bearer ' + token}
    for key in ('content-type', 'content-length', 'if-match', 'x-executable'):
        if key in request.headers:
            headers[key] = request.headers[key]
    if preview:
        for key in ('accept', 'range', 'cookie', 'origin', 'x-lumen-preview-host', 'x-lumen-app-authorization'):
            if key in request.headers:
                headers[key] = request.headers[key]
        if request.headers.get('x-lumen-app-cookie'):
            headers['Cookie'] = request.headers['x-lumen-app-cookie']
    http = httpx.AsyncClient(base_url='http://127.0.0.1:8033', timeout=None)
    authority = ExitStack()
    lineage = None

    def check():
        with authorized(identity, user, kinds=('code','app') if preview else ('code',), lock=request.method != 'GET') as (db, _):
            if lineage is not None:
                materials(db, identity, user, lineage=lineage)

    async def incoming():
        checked = time.monotonic()
        async for chunk in request.stream():
            if not chunk:
                continue
            if time.monotonic() - checked >= 1:
                await asyncio.to_thread(check)
                checked = time.monotonic()
            yield chunk
        # Retain authority only across the atomic replacement, not the whole transfer.
        if request.method != 'GET':
            await retain_authority(authority,authorized(identity, user, kinds=('code','app') if preview else ('code',)))

    def inspect():
        nonlocal lineage
        sessions = None
        if path == 'engine/session' and request.method == 'GET':
            with authorized(identity, user):
                pass
            sessions = runtime(user['id'], identity, 'GET', 'engine/session')
        with authorized(identity, user, kinds=('code','app') if preview else ('code',), lock=request.method != 'GET') as (db, _):
            if path=='engine/session' and request.method=='POST' and db.execute('''SELECT 1 FROM code_native_turns n
                JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=%s AND t.state IN ('queued','running','waiting_approval')''',(identity,)).fetchone():
                raise HTTPException(409,'Bitte den laufenden Code-Auftrag zuerst beenden.')
            if sessions is not None:
                visible=[]
                for info in sessions:
                    try:
                        with db.transaction():
                            materials(db,identity,user,session=info['id'])
                    except HTTPException as error:
                        if error.status_code not in (403,404,409):raise
                    else:visible.append(info)
                try:limit=int(request.query_params.get('limit',str(len(visible))))
                except ValueError:raise HTTPException(422,'Ungültige Verlaufsposition.') from None
                if limit<0:raise HTTPException(422,'Ungültige Verlaufsposition.')
                return Response(json.dumps(visible[:limit]),media_type='application/json',headers={'Cache-Control':'no-store'})
            if session:
                lineage = materials(db, identity, user, session=session)
            project = db.execute('SELECT head FROM code_native_projects WHERE entry_id=%s', (identity,)).fetchone()
            if not project:
                raise HTTPException(409, 'Bitte zuerst einen Projektordner anlegen oder importieren.')
            headers['X-Lumen-Code-Head'] = project['head']
    try:
        prepared=await asyncio.to_thread(inspect)
        if prepared is not None:
            await http.aclose()
            return prepared
        upstream = await http.send(http.build_request(request.method,
            endpoint(user['id'], identity, path) + ('?' + request.url.query if request.url.query else ''),
            headers=headers, content=incoming() if request.method not in ('GET', 'HEAD') else None), stream=True)
        # Release the acquired writer inline; lock waiters may occupy every inspection thread.
        authority.close()
        await asyncio.to_thread(check)
        allowed = ('content-type', 'content-length', 'etag', 'link', 'content-disposition', 'x-accel-buffering')
        if preview:
            allowed += ('location', 'set-cookie', 'content-security-policy', 'content-range', 'accept-ranges')
        response_headers = {key: upstream.headers[key] for key in allowed if key in upstream.headers}
        response_headers['Cache-Control'] = 'no-store'
        response_headers['X-Content-Type-Options'] = 'nosniff'
        if root == 'file' and request.method == 'GET':
            response_headers['Content-Disposition'] = 'attachment'
    except BaseException:
        authority.close()
        await http.aclose()
        raise

    async def output():
        checked = time.monotonic()
        try:
            if path.endswith('/events'):
                iterator = upstream.aiter_raw().__aiter__()
                pending = asyncio.create_task(anext(iterator))
                try:
                    while True:
                        done, _ = await asyncio.wait({pending}, timeout=1)
                        await asyncio.to_thread(check)
                        if done:
                            try: chunk = pending.result()
                            except StopAsyncIteration: break
                            yield chunk
                            pending = asyncio.create_task(anext(iterator))
                finally:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
            else:
                async for chunk in upstream.aiter_raw():
                    if time.monotonic() - checked >= 1:
                        await asyncio.to_thread(check)
                        checked = time.monotonic()
                    yield chunk
        finally:
            await upstream.aclose()
            await http.aclose()
            authority.close()
    response = StreamingResponse(output(), status_code=upstream.status_code, headers=response_headers)
    if preview:
        response.raw_headers = [(key,value) for key,value in response.raw_headers if key != b'set-cookie']
        response.raw_headers.extend((b'set-cookie', value.encode('latin-1')) for value in upstream.headers.get_list('set-cookie'))
    return response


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
