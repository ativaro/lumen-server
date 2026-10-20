"""Read an exact linked project source without granting a global content API."""
import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg.errors import InsufficientPrivilege
from .auth import current_user
from . import context
from .db import connection
from .mobile_devices import lock
from .project_collections import QuestionSource, grant, project, question_source_belongs, resource

router = APIRouter(prefix='/api/project-collections')


def check(db, project_id, source, user):
    project(db, project_id)
    grant(user, source.kind)
    if not question_source_belongs(db, project_id, source):
        raise HTTPException(403, 'Diese Quelle gehört nicht mehr zum Projekt.')
    if source.kind == 'file':
        row = resource(db, 'file', source.id)
        if not row:
            raise HTTPException(404, 'Die Projektdatei ist nicht mehr verfügbar.')
        if row['revision'] != source.revision:
            raise HTTPException(409, 'Die ausgewählte Dateiversion stimmt nicht überein.')


@router.post('/{project_id}/source-preview')
def preview(project_id: UUID, body: QuestionSource, response: Response, user=Depends(current_user)):
    ref = {**body.model_dump(mode='json'), 'mode': 'reference'}
    with connection(user['id']) as db:
        check(db, project_id, body, user)
        value = context.read(db, ref)
        lock(db, user, 'projects')
        grant(user, body.kind)
        try:
            db.execute('SELECT lumen_lock_project_source(%s,%s,%s,%s)',
                       (project_id, body.kind, body.id, body.revision))
        except InsufficientPrivilege:
            raise HTTPException(403, 'Die Projektquelle ist nicht mehr freigegeben.') from None
        context.read(db, ref, metadata_only=True)
        lock(db, user, 'projects')
        evidence = value.get('evidence', {'revision': body.revision,
                                        'sha256': hashlib.sha256(value['text'].encode()).hexdigest()})
        response.headers['Cache-Control'] = 'no-store'
        return {**value, 'source': ref, 'project_id': str(project_id), 'provenance': evidence}
