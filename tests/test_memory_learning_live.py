"""Opt-in semantic learning with the real engine and only synthetic statements."""
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4
import pytest
from test_engine_live import live_engine  # noqa: F401
from server import engine, memory_learner
from server.db import connection

pytestmark = pytest.mark.skipif(not os.getenv('LUMEN_LIVE_PROVIDER_CONFIG'),
                                reason='Explicit isolated provider fixture required')


def test_real_multilingual_learning_and_correction(live_engine, monkeypatch):  # noqa: F811
    client, user, _ = live_engine
    real_respond=engine.respond
    def diagnostic(*args,**kwargs):
        try:return real_respond(*args,**kwargs)
        except Exception as error:
            import traceback
            print(type(error).__name__, [(f.name,f.lineno) for f in traceback.extract_tb(error.__traceback__)])
            raise
    monkeypatch.setattr(engine,'respond',diagnostic)
    monkeypatch.setenv('PATH','/usr/bin:/bin')
    monkeypatch.setenv('LUMEN_OPENCODE_BIN',os.environ['LUMEN_LIVE_ENGINE_BIN'])
    cfg = json.loads(os.environ['LUMEN_LIVE_PROVIDER_CONFIG'])
    url = urlsplit(cfg['base_url'])
    monkeypatch.setenv('LUMEN_PROVIDER_ORIGINS', f'{url.scheme}://{url.netloc}')
    engine.store_provider(user['id'], cfg)
    response = client.put('/api/memory/preferences', json=dict(enabled=True, learn=True,
                          solutions=True, automatic=False, revision=0))
    assert response.status_code == 200
    def learn(message):
        created = client.post('/api/tasks', json=dict(workspace_id=str(user['workspace_id']),
                              prompt=message, idempotency_key=str(uuid4()))).json()
        # Only the preceding assistant acknowledgement is a fixture; extraction is actual inference.
        with connection() as db:
            task = db.execute("UPDATE tasks SET state='completed',result='Understood.' WHERE id=%s RETURNING *",
                              (created['id'],)).fetchone()
        memory_learner.learn(task)
        with connection() as db:
            assert db.execute('SELECT memory_learning FROM tasks WHERE id=%s',
                              (created['id'],)).fetchone()['memory_learning'] == 'completed'
        proposals = client.get('/api/tasks/'+created['id']+'/proposals').json()
        assert len(proposals) == 1 and proposals[0]['memory_meta']['evidence'] in message
        return proposals[0]
    first = learn('私は短い回答を好みます。')
    assert not client.get('/api/documents', params=dict(workspace=str(user['workspace_id']),kind='memory')).json()
    saved = client.post('/api/proposals/'+first['id']+'/approve')
    assert saved.status_code == 200
    identity = saved.json()['id']
    corrected = learn('I now prefer detailed answers rather than short ones.')
    assert corrected['document_id'] == identity and corrected['document_revision'] == 1
    saved = client.post('/api/proposals/'+corrected['id']+'/approve')
    assert saved.status_code == 200 and saved.json()['revision'] == 2
    assert saved.json()['body'] != first['body']
    print('PASS: real Japanese preference extraction, explicit approval, English correction of the same memory ID.')
