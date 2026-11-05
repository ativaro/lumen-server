import json
from unittest.mock import MagicMock

import httpx
import pytest

from server import engine


@pytest.mark.parametrize('timing_write_fails', [False, True])
def test_response_records_public_phase_times_without_changing_answer(monkeypatch, timing_write_fails):
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: ('http://engine', 'synthetic'))
    monkeypatch.setattr(engine, 'load_config', lambda _: {'model': 'fixture/model'})
    monkeypatch.setattr(engine, 'record_native_trace', lambda *args: None)
    db = MagicMock()
    timing_writes = []

    def execute(query, params):
        if "'{timing_ms}'" in query:
            timing_writes.append(params[0].obj)
            if timing_write_fails:
                raise RuntimeError('Synthetic diagnostic storage failure')
        return MagicMock()

    db.return_value.__enter__.return_value.execute.side_effect = execute
    monkeypatch.setattr(engine, 'connection', db)
    client_type = httpx.Client

    def reply(request):
        if request.url.path == '/mcp':
            return httpx.Response(200, json={'lumen': {'status': 'connected'}})
        if request.url.path == '/skill':
            return httpx.Response(200, json=[{'name': name} for name in engine.NATIVE_SKILLS])
        if request.url.path == '/session':
            return httpx.Response(200, json={'id': 'fixture-session'})
        if request.url.path == '/session/status':
            return httpx.Response(200, json={})
        if request.url.path.endswith('/message'):
            return httpx.Response(200, json=[{'info': {'role': 'assistant', 'finish': 'stop',
                'time': {'completed': 1}}, 'parts': [{'type': 'text', 'text': 'Private answer'}]}])
        return httpx.Response(200, json=True)

    monkeypatch.setattr(engine.httpx, 'Client', lambda **kw: client_type(transport=httpx.MockTransport(reply), **kw))
    task = dict(id='fixture-task', actor_id='fixture-user', generation=1, title='Private title',
                prompt='Private prompt', _native={'id': 'fixture'})
    assert engine.respond(task, 'Private source', lambda: None) == 'Private answer'
    assert len(timing_writes) == 1
    timings = timing_writes[0]
    phases = ['config_ready', 'engine_ready', 'mcp_ready', 'skills_ready', 'session_ready', 'model_submitted', 'first_text',
              'response_complete', 'response_cleanup_complete']
    assert set(timings) == set(phases)
    assert [timings[name] for name in phases] == sorted(timings.values())
    assert all(isinstance(value, (int, float)) and value >= 0 for value in timings.values())
    assert 'Private' not in json.dumps(timings)


def test_startup_error_still_records_elapsed_phase_without_private_error(monkeypatch):
    monkeypatch.setattr(engine, 'load_config', lambda _: {'model': 'fixture/model'})
    monkeypatch.setattr(engine, 'engine', lambda *args: (_ for _ in ()).throw(RuntimeError('Private detail')))
    writes = []
    monkeypatch.setattr(engine, '_record_timing', lambda task, timing: writes.append(dict(timing)))
    with pytest.raises(RuntimeError, match='Private detail'):
        engine.respond(dict(id='task', actor_id='user', generation=1), '', lambda: None)
    assert set(writes[0]) == {'config_ready', 'response_cleanup_complete'}


@pytest.mark.usefixtures('isolated_database')
def test_phase_updates_and_native_trace_preserve_other_task_diagnostics(monkeypatch):
    from psycopg.types.json import Jsonb
    from server.db import connection
    from test_auth import account
    from uuid import uuid4

    client, user = account()
    monkeypatch.setattr(engine, 'models', lambda **kwargs: [{'id': 'fixture/model'}])
    response = client.post('/api/tasks', json={'kind': 'assistant', 'prompt': 'Synthetic timing contract',
        'model': 'fixture/model', 'idempotency_key': str(uuid4())})
    assert response.status_code == 200, response.text
    task = response.json()
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='running',engine_trace=%s WHERE id=%s",
            (Jsonb({'admission': {'sample': 1}, 'timing_ms': {'worker_started': 2}}), task['id']))
    engine._record_timing(task, {'config_ready': 3})
    engine.record_native_trace(task, [], 'fixture/model')
    engine._record_timing(task, {'native_cleanup': 4})
    with connection(user['id']) as db:
        trace = db.execute('SELECT engine_trace FROM tasks WHERE id=%s', (task['id'],)).fetchone()['engine_trace']
    assert trace['admission'] == {'sample': 1}
    assert trace['timing_ms'] == {'worker_started': 2, 'config_ready': 3, 'native_cleanup': 4}
    assert trace['mode'] == 'native-memory' and trace['usage'] == []


def test_observation_usage_counts_distinct_sessions_and_marks_unknown(isolated_database):
    from server.db import connection
    from test_project_watch import setup_watch, due
    client, _, _, _, _, routine = setup_watch()
    task = due(routine)[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',engine_trace=%s WHERE id=%s", ('{"timing_ms":{"worker_started":2}}',task['id']))
    status = 200
    def reply(request):
        session = request.url.path.split('/')[-1]
        assert request.url.path == '/api/session/'+session and request.method == 'GET'
        return httpx.Response(status, json={'data':{'id':session,'title':'Private title',
            'tokens':{'input':11,'output':4,'reasoning':2,'cache':{'read':3,'write':0},'untrusted':'Private content'}}})
    with httpx.Client(base_url='http://engine',transport=httpx.MockTransport(reply)) as runtime:
        engine.record_watch_usage(runtime,task,'one')
        engine.record_watch_usage(runtime,task,'one')
        status = 503
        engine.record_watch_usage(runtime,task,'one')
        engine.record_watch_usage(runtime,task,'two')
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
        engine.record_watch_usage(runtime,task,'stale')
    trace = client.get('/api/tasks/'+str(task['id'])).json()['engine_trace']
    assert trace['watch_usage']=={'one':{'input':11,'output':4,'reasoning':2,'cache_read':3,'cache_write':0},'two':None}
    assert trace['timing_ms']=={'worker_started':2} and 'Private' not in json.dumps(trace)


@pytest.mark.parametrize("missing_counts", [False, True])
def test_structured_watch_response_reads_usage_without_changing_result(monkeypatch, missing_counts):
    monkeypatch.setattr(engine, "engine", lambda *args, **kwargs: ("http://engine", "synthetic"))
    monkeypatch.setattr(engine, "load_config", lambda _: {"model": "fixture/model"})
    from server import persona
    monkeypatch.setattr(persona, "load", lambda *args: {})
    writes = []
    db = MagicMock()
    def execute(sql, args):
        if "'{watch_usage}'" in sql:
            writes.append(args[0].obj)
            if missing_counts:
                raise RuntimeError("Synthetic diagnostic write failed")
        return MagicMock()
    db.return_value.__enter__.return_value.execute.side_effect = execute
    monkeypatch.setattr(engine, "connection", db)
    result = {"action": "answer"}
    async def answer(*args, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", "http://engine/session/x/message"),
            json={"info":{"role":"assistant","time":{"completed":1},"structured":result},"parts":[]})
    monkeypatch.setattr(engine, "session_response", answer)
    def reply(request):
        if request.url.path == "/session":
            return httpx.Response(200, json={"id":"round"})
        assert request.url.path == "/api/session/round" and request.method == "GET"
        return httpx.Response(200, json={"data":{"id":"round","tokens":{"input":True if missing_counts else 6,
            "output":1,"reasoning":0,"cache":{"read":0,"write":0}}}})
    http_client = httpx.Client
    monkeypatch.setattr(engine.httpx, "Client", lambda **kw: http_client(transport=httpx.MockTransport(reply), **kw))
    task=dict(id="fixture-task", actor_id="fixture-user", generation=2, prompt="fixture", title="fixture",
              watch_snapshot={"revision":1}, _structured_schema={"type":"object"})
    assert json.loads(engine.respond(task, "fixture", lambda: None)) == result
    assert writes == [{"round": None if missing_counts else {"input":6,"output":1,"reasoning":0,"cache_read":0,"cache_write":0}}]
