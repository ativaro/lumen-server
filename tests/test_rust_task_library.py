"""Archived Code entries cannot regain execution through task controls."""
import pytest

from server.db import connection
from test_auth import account
from test_code_library import make
from test_rust_api import auth,rust_server as rust_server
from test_rust_handoffs import example,transfer
from test_rust_task_rerun import restart


@pytest.mark.parametrize('operation',['rerun','handoff'])
def test_archived_code_entry_remains_blocked_across_task_lineage(rust_server,operation):
    owner,user=account()
    device,old=example(owner)
    entry=make(owner)
    with connection() as db:
        db.execute('UPDATE code_library SET last_task=%s WHERE id=%s',(old['id'],entry['id']))
    result=restart(rust_server,owner,old)
    assert result.status_code==200,result.text
    task=result.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Preserved' WHERE id=%s",(task['id'],))
    task=owner.get('/api/tasks/'+task['id']).json()
    fields={key:entry[key] for key in ('kind','title','description','definition','project_id','revision')}
    archived=owner.put('/api/code-library/'+entry['id'],json={**fields,'archived':True})
    assert archived.status_code==200,archived.text
    response=restart(rust_server,owner,task) if operation=='rerun' else rust_server.post('/api/tasks/'+task['id']+'/handoff',headers=auth(owner),json=transfer(task,device['id']))
    assert response.status_code==409,response.text
    assert owner.get('/api/tasks/'+task['id']).json()['result']=='Preserved'
