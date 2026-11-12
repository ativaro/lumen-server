"""Inbox Code grants and rule reads for the Python Inbox chat; the native owner serves the HTTP API."""
import json
from uuid import UUID
from fastapi import HTTPException
from .db import connection
from .code_library import listing, details
from .code_blocks import parse


CODE_ROUTES = {
    'GET': {'/api/context/sources',
            '/api/code-library/{identity}/block-runs','/api/code-library/{identity}/block-trigger',
            '/api/code-library/event-catalog','/api/code-library/event-sources',
            '/api/code-library/content/catalog','/api/code-library/block-proposal/{task_id}',
            '/api/code-library/{identity}/block-proposal/{task_id}'},
    'POST': {'/api/context/capability','/api/code-library/block-proposal','/api/code-library/{identity}/block-proposal',
             '/api/code-library/{identity}/block-preview','/api/code-library/{identity}/block-runs',
             '/api/code-library/{identity}/block-runs/{run_id}','/api/code-library/content/preview',
             '/api/code-library/{identity}/event-test'},
    'PUT': {'/api/code-library/{identity}'},
    'PATCH': {'/api/code-library/{identity}/block-trigger'},
}


def code_actor(db,user):
    if user.get('desktop_app')=='inbox':
        from .desktop_app_session import lock
        from .code_app_access import device
        lock(db,user,'inbox')
        principal=device(db,user)
        return principal
    if user.get('device_id'):
        from .devices import require
        require(user,'code')
    return user


def code_task(db,identity,user):
    from .code_app_access import read_task
    try:
        with db.transaction():
            principal=code_actor(db,user)
            read_task(db,identity,principal)
            return True
    except HTTPException as error:
        if error.status_code in (403,404):return False
        raise


def rules(*, user, offset=0, archived=False):
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        return listing(query='',kind='automation',project_id=None,favorite=False,archived=archived,
                   attention=False,sort='recent',offset=offset,editor='',trigger='message,calendar',user=principal)


def rule(identity: UUID, user):
    with connection(user['id']) as db:
        principal=code_actor(db,user)
        item = details(identity,principal)
    try:
        source = json.loads(parse(item['definition']['flow'])['nodes'][0]['config'])
        assert item['kind']=='automation' and source.get('trigger',{}).get('kind') in ('message','calendar')
    except (KeyError,ValueError,AssertionError):
        raise HTTPException(404,'Diese Automation ist keine Inbox-Regel.') from None
    return item
