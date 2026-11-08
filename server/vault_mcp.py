"""Create credential-free MCP consent requests; Rust owns approval and live grants."""
from typing import Literal
from uuid import UUID
from urllib.parse import unquote

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from .db import connection
from . import service_access as broker, vault_catalogue as vault

class Action(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['mcp'] = 'mcp'
    title: str = Field(min_length=1, max_length=100)
    path: str = Field(default='', max_length=1000)
    connection_id: UUID
    revision: StrictInt = Field(ge=0)

    @model_validator(mode='after')
    def relative_path(self):
        value = unquote(self.path)
        if self.path and (not self.path.startswith('/') or self.path.startswith('//') or '#' in value
                         or '\\' in value or any(ord(c) <= 32 or ord(c) >= 127 for c in value)
                         or any(p in ('.', '..') for p in value.split('/'))):
            raise ValueError('Use an origin-relative MCP path without credentials or traversal')
        return self



def propose(user, identity, entry_id, title, path, reason, connection_id=None):
    revision = 0
    if connection_id:
        with connection(user['id']) as db:
            row = owned(db, connection_id, user)
            cfg = broker.config(row)
            if cfg['vault_ref']['entry_id'] != entry_id:
                raise HTTPException(409, 'Die Verbindung verweist auf einen anderen Tresoreintrag.')
            revision = row['revision']
            title, path = row['title'], cfg['path']
    action = Action(title=title, path=path, connection_id=connection_id or identity, revision=revision)
    return vault.propose(user, identity, 'personal', entry_id, action, reason)


def owned(db, identity, user):
    row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE',
                     (identity, user['id'])).fetchone()
    if not row or not broker.config(row).get('vault_ref'):
        raise HTTPException(404, 'Diese Vault-Verbindung wurde nicht gefunden.')
    return row
