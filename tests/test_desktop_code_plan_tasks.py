"""Pure Code suggestions retain fresh-insert provenance and live device authority."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

from database import connection
from task_oracle import submit
from task_oracle import TaskRequest
from test_desktop_code_delegation import environment


def prepared(user,actor):
    """A text proposal task bound to the Code device's workflow grant, as the Code app submits it."""
    with connection(user['id']) as db:
        revision=db.execute('SELECT lumen_lock_code_workflow_device(%s,NULL) AS revision',(actor['device_id'],)).fetchone()['revision']
        task=submit(TaskRequest(kind='text_transform',prompt='Lumen Vorschlag',
                    idempotency_key='code-plan:'+str(uuid4())),{'id':user['id'],'device_id':actor['device_id']},transaction=db)
        db.execute('SELECT lumen_bind_code_plan_task(%s,%s,%s)',(task['id'],actor['device_id'],revision))
        return task








