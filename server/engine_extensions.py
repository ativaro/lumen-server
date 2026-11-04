"""Read-only extension inventory; credentials and runtime configuration stay private."""
import re
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .auth import current_user
from . import engine, remote_mcp

router = APIRouter(prefix='/api/engine')


class Extension(BaseModel):
    name: str
    description: str
    status: Literal['configured', 'disabled', 'approval_required', 'auth_required', 'not_granted']
    source: str
    content: str = ''


class Inventory(BaseModel):
    mcp: list[Extension]
    skills: list[Extension]
    plugins: list[Extension] | None
    issues: list[str]


def plugin_name(value):
    spec = value[0] if isinstance(value, list) and value else value
    if not isinstance(spec, str):
        return None
    if re.fullmatch(r'(?:@[\w.-]+/)?[\w.-]+(?:@[\w.^~+*-]+)?', spec):
        return spec[:200]
    return 'Externes Plugin' if '://' in spec and not spec.startswith('file:') else 'Lokales Plugin'


def product_skill(name):
    text = (Path(__file__).with_name('skills') / name / 'SKILL.md').read_text()
    header = text.split('---', 2)[1]
    description = next((line.partition(':')[2].strip().strip('\"\'')
                        for line in header.splitlines() if line.startswith('description:')), '')
    return dict(name=name, description=description, content=text, status='configured', source='Lumen')


@router.get('/extensions', response_model=Inventory)
def inventory(user=Depends(current_user)):
    result = dict(mcp=[dict(name='Lumen', status='configured', source='Lumen Server',
        description='Interne Lumen-Werkzeuge. Inhalte und Aktionen werden für jeden Auftrag freigegeben.')],
        skills=[product_skill(name) for name in engine.NATIVE_SKILLS], plugins=[], issues=[])
    try:
        for row in remote_mcp.connections(user):
            status = ('disabled' if not row['enabled'] else 'approval_required' if row['target_approval_required']
                      else 'auth_required' if row['oauth'] and not row['oauth_ready'] else 'configured')
            result['mcp'].append(dict(name=row['title'], status=status,
                source='Vault' if row['credential_source']=='vault' else 'Dienstzugänge',
                description='Die Verbindung und ihre Freigaben werden beim Auftrag geprüft.'))
    except HTTPException as error:
        if error.status_code != 403:
            raise
        result['issues'].append('Die Dienstzugänge sind für dieses Gerät nicht freigegeben.')
    try:
        # The ordinary account setup profile has no delegated service credentials or remote MCPs.
        url, password = engine.engine(user['id'])
        with httpx.Client(base_url=url, auth=('opencode', password), timeout=5) as client:
            config = client.get('/config'); config.raise_for_status(); config = config.json()
            skills = client.get('/skill'); skills.raise_for_status(); skills = skills.json()
        if not isinstance(config, dict) or not isinstance(config.get('plugin', []), list) or not isinstance(skills, list):
            raise ValueError('Invalid extension metadata')
        result['plugins'] = [dict(name=name, status='configured', source='OpenCode', description='Zusätzlich konfiguriertes Plugin.')
                             for value in config.get('plugin', []) if (name := plugin_name(value))]
        known = set(engine.NATIVE_SKILLS)
        for row in skills:
            if isinstance(row, dict) and isinstance(row.get('name'), str) and row['name'] not in known:
                result['skills'].append(dict(name=row['name'][:200], description=str(row.get('description', ''))[:2000],
                    content=str(row.get('content', ''))[:32000], status='not_granted', source='OpenCode'))
    except (httpx.HTTPError, ValueError, RuntimeError, OSError):
        result['plugins'] = None
        result['issues'].append('OpenCode konnte nicht ausgelesen werden. Die Plugin-Liste ist derzeit unbekannt.')
    return result
