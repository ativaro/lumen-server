"""Select read-only sources; their MCP transport and credentials are native-owned."""
import json
import os
from typing import Literal
from uuid import UUID

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .db import connection
from .project_collections import project
from . import remote_mcp, service_access as broker

class MCPSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['mcp']
    connection_id: UUID
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict = Field(default_factory=dict)

    @field_validator('arguments')
    @classmethod
    def bounded_arguments(cls, value):
        if len(json.dumps(value, allow_nan=False)) > 8000:
            raise ValueError('Die Werkzeugparameter sind zu groß.')
        return value


def authorize(db, user, project_id, identity, expected=None, lock=False):
    remote_mcp.device_access(user)
    selected = project(db, project_id)
    if selected['archived'] or selected['role'] not in ('manager','editor'):
        raise HTTPException(409, 'Das beobachtete Projekt ist archiviert.')
    with connection() as lookup:
        if not lookup.execute('SELECT 1 FROM users WHERE id=%s AND active', (user['id'],)).fetchone():
            raise HTTPException(403, 'Die Anmeldung ist nicht mehr verfügbar.')
    row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked' + (' FOR SHARE' if lock else ''),
                     (identity, user['id'])).fetchone()
    if not row or row['data_owner'] != remote_mcp.personal_owner(user):
        raise HTTPException(404, 'Die MCP-Verbindung ist nicht verfügbar.')
    cfg = broker.config(row)
    remote_mcp.checked(row, cfg)
    if str(project_id) not in cfg.get('project_ids', []):
        raise HTTPException(403, 'Diesen Dienst zuerst ausdrücklich für das Projekt freigeben.')
    if expected is not None and row['revision'] != expected:
        raise HTTPException(409, 'Die MCP-Freigabe wurde geändert.')
    return row, cfg


def read(user, project_id, selection, revision, check_only=False):
    value = dict(purpose='project-watch-mcp-check' if check_only else 'project-watch-mcp', user_id=str(user['id']), project_id=str(project_id),
                 selection=selection.model_dump(mode='json'), revision=revision)
    token = broker.service_cipher().encrypt(json.dumps(value).encode()).decode()
    from .mcp_gateway import base_url
    base = base_url()
    try:
        response = httpx.post(base+'/api/internal/project-watch-mcp', headers={
            'Authorization':'Bearer '+token, 'Origin':os.environ.get('LUMEN_ORIGIN','https://localhost:18443')},
                              timeout=35, trust_env=False, follow_redirects=False)
        if response.status_code>=400:
            status = response.status_code if response.status_code in (400,403,404,409,413,422) else 503
            raise HTTPException(status, 'Die ausgewählte MCP-Quelle ist nicht verfügbar oder nicht mehr freigegeben.')
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, 'Die ausgewählte MCP-Quelle ist vorübergehend nicht erreichbar.') from None
