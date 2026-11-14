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


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_plan_worker_does_not_publish_after_original_device_grant_changes(monkeypatch):
    from native_worker import execute
    owner,user,device,native,code,actor=environment()
    task=prepared(user,actor)
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    assert owner.put(path,json={'areas':['code','notes'],'revision':before['revision']}).status_code==200
    monkeypatch.setattr('native_worker.respond',lambda *args:pytest.fail('No model call after revocation'))
    execute(task['id'])
    with connection(user['id']) as db:
        row=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['state']=='cancelled' and not row['result']
