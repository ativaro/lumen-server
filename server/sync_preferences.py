"""Account-owned, opt-in UI preferences. Never carries authorization or credentials."""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .devices import device_user, require
from .db import connection

router = APIRouter()

class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    language: Literal['de', 'en'] = 'de'
    appearance: Literal['glass', 'graphite', 'atelier', 'midnight', 'clear', 'system'] = 'glass'

class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0)
    enabled: bool
    profile: Profile


def read(user):
    with connection(user['id']) as db:
        row = db.execute('SELECT profile,enabled,revision FROM sync_preferences WHERE user_id=%s', (user['id'],)).fetchone()
    return row or dict(profile=Profile().model_dump(), enabled=False, revision=0)


def write(body, user):
    with connection(user['id']) as db:
        values = (Jsonb(body.profile.model_dump()), body.enabled, user['id'])
        if body.revision == 0:
            row = db.execute('INSERT INTO sync_preferences(profile,enabled,user_id) VALUES(%s,%s,%s) ON CONFLICT(user_id) DO NOTHING RETURNING profile,enabled,revision', values).fetchone()
        else:
            row = db.execute('UPDATE sync_preferences SET profile=%s,enabled=%s,revision=revision+1 WHERE user_id=%s AND revision=%s RETURNING profile,enabled,revision', (*values, body.revision)).fetchone()
        if not row: raise HTTPException(409, 'Einstellungen wurden inzwischen geändert. Bitte erneut laden.')
    return row


@router.get('/api/sync-preferences')
def get_preferences(user=Depends(current_user)): return read(user)

@router.put('/api/sync-preferences')
def put_preferences(body: Change, user=Depends(current_user)): return write(body, user)

@router.get('/bridge/sync-preferences')
def get_device_preferences(user=Depends(device_user)):
    require(user, 'preferences_sync')
    return read(user)

@router.post('/bridge/sync-preferences')
def post_device_preferences(body: Change, user=Depends(device_user)):
    require(user, 'preferences_sync')
    return write(body, user)
