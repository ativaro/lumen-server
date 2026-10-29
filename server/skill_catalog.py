"""Public product instructions, not user skills, data or credentials."""
from hashlib import sha256
from pathlib import Path
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

router = APIRouter(prefix='/api/skills')
SHARED = ('lumen-service-access', 'lumen-memory', 'lumen-audio', 'lumen-project-tasks', 'lumen-documents', 'lumen-inbox')
ROOT = Path(__file__).with_name('skills')


@router.get('/index.json')
def index():
    return {'skills': [dict(name=name, files=['SKILL.md'],
        version=sha256((ROOT / name / 'SKILL.md').read_bytes()).hexdigest()) for name in SHARED]}


@router.get('/{name}/SKILL.md')
def read(name: str):
    if name not in SHARED:
        raise HTTPException(404, 'Skill nicht gefunden.')
    return Response((ROOT / name / 'SKILL.md').read_bytes(), media_type='text/markdown')
