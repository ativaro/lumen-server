"""A reviewed complete app receives its own private files and runtime."""
from uuid import UUID, uuid5
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .code_runtime_api import principal
from .code_project_access import authorized
from .code_runtime_client import request as runtime
from .code_library import public, record
from .rust_tools import code_request

router = APIRouter(prefix='/api/code-library')
bridge = APIRouter(prefix='/bridge/code-library')
# Read existing publications without reviving the removed automatic server process.
LEGACY_STATIC_SERVER = 'python -m http.server "$PORT" --bind 127.0.0.1'


def startup(command):
    return '' if command == LEGACY_STATIC_SERVER else command


class Snapshot(BaseModel):
    model_config = ConfigDict(extra='forbid')
    path: str = Field(min_length=1)


class Publish(Snapshot):
    operation_id: UUID
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    title: str = Field(min_length=1, max_length=160)
    command: str = ''
    ports: list[Annotated[str, Field(pattern=r'^(PORT|[A-Z][A-Z0-9_]*_PORT)$')]] = Field(default_factory=list)
    connect_ports:list[Annotated[int,Field(ge=1,le=65535)]]=Field(default_factory=list)


@router.post('/{identity}/runtime/app-snapshot')
def snapshot(identity: UUID, body: Snapshot, user=Depends(principal)):
    with authorized(identity, user):
        return runtime(user['id'], identity, 'POST', 'snapshot', body.model_dump())


@router.post('/{identity}/runtime/publish')
def publish(identity: UUID, body: Publish, user=Depends(principal)):
    app_id = uuid5(identity, 'native-app:' + str(body.operation_id))
    with authorized(identity, user, lock=False) as (db, source):
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('code-publish:' + str(identity),))
        # FOR SHARE keeps the reviewed revision and still lets the native owner reference the source.
        current = db.execute('SELECT revision FROM code_library WHERE id=%s FOR SHARE', (identity,)).fetchone()
        if not current or current['revision'] != source['revision']:
            raise HTTPException(409, 'Code-Projekt inzwischen geändert. Bitte neu laden.')
        previous = db.execute('SELECT * FROM code_native_apps WHERE entry_id=%s', (app_id,)).fetchone()
        if previous:
            item = record(db, app_id)
            if (previous['sha256'], previous['source_path'], startup(previous['command']), previous['ports'],previous['connect_ports'], item['title']) != (body.sha256, body.path, startup(body.command), body.ports,body.connect_ports, body.title):
                raise HTTPException(409, 'Dieser App-Speichervorgang wurde bereits anders verwendet.')
            return public(item)
        result = runtime(user['id'], identity, 'POST', 'publish',
                         {'app_id': str(app_id), 'path': body.path, 'sha256': body.sha256})
        # The native Code library owner saves the reviewed app and its runtime rows in one unit.
        item = code_request({'id': user['id']}, 'POST', '/api/code-library', dict(
            kind='app', title=body.title, project_id=str(source['project_id']) if source['project_id'] else None,
            definition={'runtime': 'native', 'code_entry': str(identity), 'code_revision': str(source['revision']),
                        'code_sha256': body.sha256}), entry=app_id, runtime=dict(head=result['head'], app=dict(
                source=str(identity), path=body.path, sha256=body.sha256, command=body.command,
                ports=body.ports, connect_ports=body.connect_ports)))
        return public(item)


@router.post('/{identity}/runtime/launch')
@bridge.post('/{identity}/runtime/launch')
def launch(identity: UUID, user=Depends(principal)):
    with authorized(identity, user, kinds=('code','app')) as (db, item):
        app = db.execute('SELECT command,ports,connect_ports FROM code_native_apps WHERE entry_id=%s', (identity,)).fetchone()
        if app:
            runtime(user['id'], identity, 'POST', 'ports', {'names': app['ports'],'connect':app['connect_ports']})
        return runtime(user['id'], identity, 'POST', 'launch', {'command': startup(app['command']) if app else None})
