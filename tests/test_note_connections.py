from uuid import uuid4
import pytest
from fastapi import HTTPException
from database import connection
from tool_dispatch import invoke
from test_auth import account
from rust_tool_fixture import running


def setup():
    owner,user=account()
    def note(title):
        r=owner.post('/api/documents',json=dict(title=title,body='Evidence 日本語',ai_allowed=True));r.raise_for_status();return r.json()
    a,b=note('Source'),note('Target')
    # The native dispatcher serves a running task only.
    return owner,user,a,b,running(owner,user)


def preview(task,a,b):
    return invoke(task,'lumen_notes_propose_connections',dict(id=a['id'],revision=a['revision'],targets=[b['id']],reason='Both describe the same verified project.'),uuid4())




@pytest.mark.parametrize('change',['revision','consent','foreign'])
def test_connection_targets_rechecked_and_resource_scoped(isolated_database,change):
    owner,user,a,b,task=setup()
    if change=='foreign':
        other,who=account();foreign=other.post('/api/documents',json=dict(title='Private',body='Hidden',ai_allowed=True)).json()
        with pytest.raises(HTTPException):preview(task,a,foreign)
        return
    p=preview(task,a,b)
    if change=='revision':
        updated=owner.patch('/api/documents/'+b['id'],json=dict(revision=b['revision'],title=b['title'],body='Different'));updated.raise_for_status()
    else:
        with connection() as db:db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(b['id'],))
    assert owner.post('/api/proposals/'+p['id']+'/approve',json={}).status_code==409
    assert owner.get('/api/documents/'+a['id']).json()['body']==a['body']


