from uuid import UUID, uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server.assistant_tools import invoke
from server.proposals import apply
from test_auth import account


def setup():
    owner,user=account()
    def note(title):
        r=owner.post('/api/documents',json=dict(workspace_id=str(user['workspace_id']),title=title,body='Evidence 日本語',ai_allowed=True));r.raise_for_status();return r.json()
    a,b=note('Source'),note('Target')
    task=owner.post('/api/tasks',json=dict(workspace_id=str(user['workspace_id']),prompt='Find relations',idempotency_key=str(uuid4()))).json()
    task={**task,'id':UUID(task['id']),'actor_id':user['id'],'workspace_id':user['workspace_id']}
    return owner,user,a,b,task


def preview(task,a,b):
    return invoke(task,'lumen_notes_propose_connections',dict(id=a['id'],revision=a['revision'],targets=[b['id']],reason='Both describe the same verified project.'),uuid4())


def test_preview_manual_apply_connection_resolution_and_undo(isolated_database):
    owner,user,a,b,task=setup();p=preview(task,a,b)
    assert owner.get('/api/documents/'+a['id']).json()['body']==a['body']
    assert p['before']['review']['targets'][0]['revision']==b['revision']
    assert apply(UUID(p['id']),user,generation=task['generation']) is None
    saved=owner.post('/api/proposals/'+p['id']+'/approve',json={});saved.raise_for_status()
    assert '/?document='+b['id'] in saved.json()['body']
    assert owner.get('/api/documents/'+a['id']+'/connections').json()[0]['id']==b['id']
    undone=owner.post('/api/proposals/'+p['id']+'/undo',json={});undone.raise_for_status()
    assert undone.json()['body']==a['body']


@pytest.mark.parametrize('change',['revision','consent','foreign'])
def test_connection_targets_rechecked_and_workspace_scoped(isolated_database,change):
    owner,user,a,b,task=setup()
    if change=='foreign':
        other,who=account();foreign=other.post('/api/documents',json=dict(workspace_id=str(who['workspace_id']),title='Private',body='Hidden',ai_allowed=True)).json()
        with pytest.raises(HTTPException):preview(task,a,foreign)
        return
    p=preview(task,a,b)
    if change=='revision':
        updated=owner.patch('/api/documents/'+b['id'],json=dict(revision=b['revision'],title=b['title'],body='Different'));updated.raise_for_status()
    else:
        with connection() as db:db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(b['id'],))
    assert owner.post('/api/proposals/'+p['id']+'/approve',json={}).status_code==409
    assert owner.get('/api/documents/'+a['id']).json()['body']==a['body']


def test_explicit_preview_stays_manual_and_synced_paths_resolve(isolated_database):
    owner,user,a,b,task=setup()
    with connection() as db:
        db.execute("UPDATE documents SET note_path='Folder/a.md',body='[Target](../b.md)' WHERE id=%s",(a['id'],))
        db.execute("UPDATE documents SET note_path='b.md' WHERE id=%s",(b['id'],))
    assert owner.get('/api/documents/'+a['id']+'/connections').json()[0]['id']==b['id']
    p=invoke(task,'lumen_notes_propose_edit',dict(id=a['id'],revision=a['revision'],title='New title',body='Preview only',reason='Clarify wording',manual_review=True),uuid4())
    assert apply(UUID(p['id']),user,generation=task['generation']) is None
    stranger,_=account()
    assert stranger.get('/api/documents/'+a['id']+'/connections').status_code==404
