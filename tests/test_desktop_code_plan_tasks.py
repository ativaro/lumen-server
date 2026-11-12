"""Pure Code suggestions retain fresh-insert provenance and live device authority."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

from server.db import connection
from server.code_app_access import request,bind_plan
from server.desktop_app_tasks import lock,Denied
from server.jobs import submit,TaskRequest
from test_desktop_code_delegation import environment


def prepared(user,actor):
    with connection(user['id']) as db,request(db,actor) as principal:
        task=submit(TaskRequest(kind='text_transform',prompt='Lumen Vorschlag',
                    idempotency_key='code-plan:'+str(uuid4())),principal,transaction=db)
        return bind_plan(db,task,principal)


def test_prepared_plan_is_pure_private_and_runs_after_ui_cookie_expiry(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    task=prepared(user,actor)
    with connection(user['id']) as db:
        with pytest.raises(InsufficientPrivilege):
            with db.transaction():db.execute('SELECT * FROM code_plan_tasks').fetchall()
        assert lock(db,task['id']) is True
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(actor['csrf'],))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:'Lumen Vorschlag geprüft')
    execute(task['id'])
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['state']=='completed' and row['result']=='Lumen Vorschlag geprüft'
        assert row['kind']=='text_transform' and not row['tools_enabled'] and not row['attachments'] and not row['service_refs']


def test_committed_native_tasks_cannot_be_relabelled_as_ui_plan_tasks():
    owner,user,device,native,code,actor=environment()
    old=submit(TaskRequest(kind='text_transform',prompt='Old native task',idempotency_key='code-plan:'+str(uuid4())),
               {'id':user['id'],'device_id':device['id']})
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db,request(db,actor) as principal:
            db.execute('UPDATE tasks SET created=transaction_timestamp() WHERE id=%s',(old['id'],))
            bind_plan(db,old,principal)
    assert error.value.status_code==403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM code_plan_tasks WHERE task_id=%s',(old['id'],)).fetchone()


@pytest.mark.parametrize('field,value',[('prompt','Changed after publication'),('tools_enabled',True),('kind','assistant')])
def test_plan_contract_cannot_gain_tools_or_change_its_input(field,value):
    from psycopg import sql
    owner,user,device,native,code,actor=environment()
    task=prepared(user,actor)
    with connection(user['id']) as db:
        db.execute(sql.SQL('UPDATE tasks SET {}=%s WHERE id=%s').format(sql.Identifier(field)),(value,task['id']))
    with pytest.raises(Denied):
        with connection(user['id']) as db:lock(db,task['id'])


def test_plan_worker_does_not_publish_after_original_device_grant_changes(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    task=prepared(user,actor)
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    assert owner.put(path,json={'areas':['code','notes'],'revision':before['revision']}).status_code==200
    monkeypatch.setattr('server.task_execution.respond',lambda *args:pytest.fail('No model call after revocation'))
    execute(task['id'])
    with connection(user['id']) as db:
        row=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert row['state']=='cancelled' and not row['result']
