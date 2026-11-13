import json
from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection


@pytest.mark.parametrize('mutation', ['edit', 'revoke', 'forget'])
def test_worker_context_receipts_recheck_sources_and_followups(isolated_database, monkeypatch, tmp_path, mutation):
    from server import native_tools
    import native_worker as task_execution
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr(native_tools, 'enabled', lambda task: False)
    client, user = account()
    stranger, _ = account()
    note = client.post('/api/documents', json=dict(
        title='Alpine train',body='Take the blue alpine train.',ai_allowed=True)).json()
    response = client.post('/api/tasks',json=dict(prompt='Alpine train',idempotency_key=str(uuid4())))
    assert response.status_code==200,response.text
    first=response.json()
    with connection() as db:
        db.execute('UPDATE tasks SET tools_enabled=false WHERE id=%s',(first['id'],))
    seen=[]
    def respond(task, context, check, progress):
        check();seen.append(context)
        return json.dumps(dict(action='answer',text='Synthetic answer')) if '_service_schema' in task else 'Synthetic answer'
    monkeypatch.setattr(task_execution, 'respond', respond)
    task_execution.execute(first['id'])
    out=client.get('/api/tasks/'+first['id']).json()
    assert out['state']=='completed', out.get('error')
    assert len(seen)==1 and 'blue alpine train' in seen[0]
    assert 'Source-kind: note; revision: 1; reader: lumen_notes_read' in seen[0]
    url='/api/tasks/'+first['id']+'/sources'
    result=client.get(url).json()
    assert result['items'][0]['id']==note['id'] and result['items'][0]['state']=='current'
    assert stranger.get(url).status_code==404
    with connection(user['id']) as db:
        refs=db.execute('SELECT context_sources FROM tasks WHERE id=%s',(first['id'],)).fetchone()['context_sources']
        assert refs==[dict(id=note['id'],revision=1)]
    followup=client.post('/api/tasks',json=dict(
        parent_id=first['id'],prompt='Repeat that',idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute('UPDATE tasks SET tools_enabled=false WHERE id=%s',(followup['id'],))
    if mutation=='forget':
        client.delete('/api/documents/'+note['id'],params={'revision':1}).raise_for_status()
    else:
        client.patch('/api/documents/'+note['id'],json=dict(title=note['title'],
            body='Take the red train.' if mutation=='edit' else note['body'],revision=1,
            ai_allowed=mutation!='revoke')).raise_for_status()
    result=client.get(url).json()
    if mutation=='edit':assert result['items'][0]['state']=='changed'
    else:assert result==dict(items=[],unavailable=1)
    task_execution.execute(followup['id'])
    assert client.get('/api/tasks/'+followup['id']).json()['state']=='failed'
    assert len(seen)==1
