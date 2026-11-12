"""Project routes still owned by Python: model catalogue, fork entry writer and turn producer."""
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .devices import device_user
from .code_project_access import authorized
from .code_runtime_client import request as runtime
from .code_native_turns import Turn

router = APIRouter(prefix='/api/code-library')


def principal(request: Request):
    return device_user(request) if request.url.path.startswith('/bridge/') else current_user(request)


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
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('code-fork:'+str(target),))
        result=runtime(user['id'],identity,'POST','fork',{'other':str(target),'branch':body.branch})
        # Only a finished runtime copy is saved: the native owner writes entry and head in one unit.
        return code_request({'id':user['id']},'POST','/api/code-library',
                            dict(kind='code',title=body.title,project_id=str(source['project_id']) if source['project_id'] else None),
                            entry=target,runtime=dict(head=result['head']))


@router.post('/{identity}/runtime/turns')
def start_turn(identity: UUID, body: Turn, user=Depends(principal)):
    from .code_native_turns import start
    return start(identity, body, user)


bridge = APIRouter()


for route in router.routes:
    bridge.add_api_route(route.path.replace('/api/', '/bridge/', 1), route.endpoint, methods=list(route.methods))
