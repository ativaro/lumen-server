import ast
import inspect
import runpy
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from server import engine as e
from server.app import app
from test_auth import account


class Process:
    def __init__(self, root):
        self.root = Path(root)
        self.alive = True
        self.calls = []
        self.timeout = False
        self.timeout_after_kill = False
        self.error = False
        self.before_wait = lambda: None

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.calls.append('terminate')

    def wait(self, timeout=None):
        self.calls.append(('wait', timeout))
        self.before_wait()
        if self.error:
            raise RuntimeError('Synthetic reap failure')
        if self.timeout and ('kill' not in self.calls or self.timeout_after_kill):
            raise subprocess.TimeoutExpired('synthetic-engine', timeout)
        self.alive = False
        return 0

    def kill(self):
        self.calls.append('kill')


@pytest.fixture
def engines(monkeypatch, tmp_path, engine_sdk):
    state = SimpleNamespace(children=[], maximum=0, failure=None, health=200, starts=[], requests=[])
    binary = tmp_path / 'synthetic-engine'
    binary.touch()
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_OPENCODE_BIN', str(binary))
    monkeypatch.setattr(e, '_processes', {})
    monkeypatch.setattr(e, '_setup_users', set())
    monkeypatch.setattr(e, '_lock', threading.Lock())

    def spawn(command, **kwargs):
        assert command[-1] == 'engine-start'
        assert 'OPENCODE_CONFIG_CONTENT' not in kwargs['env'] and 'LUMEN_DATABASE_URL' not in kwargs['env']
        child = Process(tmp_path / 'synthetic-runtime' / str(len(state.children)))
        child.url = 'http://127.0.0.1:'+str(19000+len(state.children))
        state.children.append(child)
        state.maximum = max(state.maximum, sum(p.alive for p in state.children))
        return child

    def response(request):
        state.requests.append((request.method, request.url.path))
        if request.url.path == '/global/health':
            return httpx.Response(state.health)
        if request.url.path == '/config/providers':
            if state.failure == 'connect':
                raise httpx.ConnectError('Synthetic HTTP failure', request=request)
            if state.failure == 'empty':
                return httpx.Response(200, json={'providers': [{'id': 'opencode', 'models': {}}]})
            if state.failure == 'http':
                return httpx.Response(503, text='private upstream detail')
            if state.failure == 'json':
                return httpx.Response(200, text='{')
            return httpx.Response(200, json={'providers': [
                {'id': 'opencode', 'models': {
                    'free': {'cost': {'input': 0, 'output': 0}},
                    'paid': {'cost': {'input': 1, 'output': 1}},
                }},
                {'id': 'other', 'models': {'paid': {'cost': {'input': 1, 'output': 1}}}},
            ]})
        if request.url.path.endswith('/message'):
            return httpx.Response(200, json=[{'info': {'role': 'assistant', 'time': {'completed': 1}},
                                            'parts': [{'type': 'text', 'text': 'OK'}]}])
        return httpx.Response(200, json={'id': 'synthetic-session'})

    real_client = httpx.Client
    transport = httpx.MockTransport(response)
    monkeypatch.setattr(e.subprocess, 'Popen', spawn)
    def get(url, **kwargs):
        with real_client(transport=transport) as client:
            return client.get(url, **kwargs)

    monkeypatch.setattr(e.httpx, 'get', get)
    monkeypatch.setattr(e.httpx, 'Client', lambda **kwargs: real_client(transport=transport, **kwargs))
    def ready(process, payload, check):
        import json
        state.starts.append(json.loads(payload))
        check()
        if process.poll() is not None or not e.httpx.get(process.url+'/global/health').is_success:
            raise RuntimeError('Die KI-Engine antwortet nicht rechtzeitig.')
        check()
        return process.url, 'synthetic-password'
    monkeypatch.setattr(e.engine_bootstrap, 'ready', ready)
    return state


@pytest.mark.usefixtures('isolated_database')
def test_real_get_then_setup_handlers_keep_only_one_short_lived_child(engines):
    client, user = account()
    e.store_provider(user['id'], dict(provider='opencode', api_key='synthetic-paid-key'))
    response = client.get('/api/provider/models')
    assert response.status_code == 200
    assert {row['id'] for row in response.json()} == {'opencode/free', 'opencode/paid', 'other/paid'}
    assert not e._processes and not any(p.alive for p in engines.children)
    response = client.post('/api/provider/setup', json={'model': 'opencode/free'})
    assert response.status_code == 200, response.text
    assert e.load_config(user['id'])['model'] == 'opencode/free'
    assert len(engines.children) == 2 and engines.maximum == 1
    assert all(s['runtime'] == {'native': None, 'vision': False} for s in engines.starts)
    assert all(p.calls == ['terminate', ('wait', 5)] for p in engines.children)
    assert not e._processes and not e._setup_users


@pytest.mark.usefixtures('isolated_database')
def test_full_catalogue_remains_available_to_bridge_and_task_validation(engines):
    client, user = account()
    e.store_provider(user['id'], dict(provider='opencode', api_key='synthetic-paid-key'))
    device = client.post('/api/devices', json={'name': 'Synthetic', 'capabilities': ['tasks']}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    response = native.get('/bridge/models')
    assert response.status_code == 200, response.text
    assert {row['id'] for row in response.json()['items']} == {'opencode/free', 'opencode/paid', 'other/paid'}
    response = client.post('/api/tasks', json={'kind': 'assistant', 'prompt': 'Synthetic model validation',
                                             'model': 'other/paid', 'idempotency_key': str(uuid4())})
    assert response.status_code == 200, response.text
    assert response.json()['model'] == 'other/paid'
    assert not e._processes and not any(p.alive for p in engines.children)


@pytest.mark.parametrize('status', [200, 503])
def test_compatible_catalogue_uses_provider_without_starting_engine(engines, monkeypatch, status):
    cfg = {'provider': 'compatible', 'base_url': 'https://models.example/v1',
           'api_key': 'synthetic-key', 'model': 'compatible/current'}
    monkeypatch.setenv('LUMEN_PROVIDER_ORIGINS', 'https://models.example')
    monkeypatch.setattr(e, 'load_config', lambda _: cfg)
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        return httpx.Response(status, json={'data': [{'id': 'current'}, {'id': 'other'}]},
                              request=httpx.Request('GET', url))
    monkeypatch.setattr(e.httpx, 'get', get)
    if status == 200:
        assert {row['id'] for row in e.models(user={'id': 'synthetic'})} == {'compatible/current', 'compatible/other'}
    else:
        with pytest.raises(e.HTTPException) as error:
            e.models(user={'id': 'synthetic'})
        assert error.value.status_code == 502
    assert calls[0] == ('https://models.example/v1/models', {
        'headers': {'Authorization': 'Bearer synthetic-key'}, 'timeout': 20, 'follow_redirects': False})
    assert not engines.children and not e._processes and not e._setup_users


def test_compatible_catalogue_checks_current_origin_grant(engines, monkeypatch):
    monkeypatch.setattr(e, 'load_config', lambda _: {'base_url': 'https://revoked.example/v1'})
    monkeypatch.setattr(e, 'provider_origin_allowed', lambda _: False)
    with pytest.raises(e.HTTPException) as error:
        e.models(user={'id': 'synthetic'})
    assert error.value.status_code == 502
    assert not engines.children and not e._setup_users


@pytest.mark.usefixtures('isolated_database')
@pytest.mark.parametrize('method,path', [('get', '/api/provider/models'), ('post', '/api/provider/models'),
                                       ('post', '/api/provider/setup')])
@pytest.mark.parametrize('failure', ['http', 'json'])
def test_http_and_parser_errors_reap_catalogue_or_wizard_child(engines, method, path, failure):
    client, user = account()
    e.store_provider(user['id'], dict(provider='opencode', api_key='synthetic-paid-key'))
    engines.failure = failure
    response = getattr(client, method)(path, **({'json': {}} if method == 'post' else {}))
    assert response.status_code == 502 and 'private upstream detail' not in response.text
    assert engines.children and not any(p.alive for p in engines.children)
    assert not e._processes and not e._setup_users


@pytest.mark.usefixtures('isolated_database')
def test_busy_catalogue_does_not_start_a_child_or_release_foreign_lock(engines):
    client, user = account()
    assert e.start_setup(user['id'])
    try:
        assert client.get('/api/provider/models').status_code == 429
        assert not engines.children and bool(e._setup_users)
    finally:
        e.finish_setup(user['id'])


@pytest.mark.usefixtures('isolated_database')
def test_catalogue_preserves_active_account_and_native_engines(engines):
    client, user = account()
    e.store_provider(user['id'], dict(provider='opencode', api_key='synthetic-paid-key'))
    prefix = (str(user['id']), 'account')
    active = [Process('account'), Process('native')]
    for suffix, proc in zip(['ordinary', 'native:synthetic:hash'], active):
        e._processes[(*prefix, suffix)] = (proc, '', '', time.monotonic())
    assert client.get('/api/provider/models').status_code == 200
    assert all(proc.alive and not proc.calls for proc in active)
    assert len(e._processes) == 2 and not any(proc.alive for proc in engines.children)


def test_setup_cleanup_waits_then_kills_before_releasing_slot_and_lock(engines):
    assert e.start_setup('synthetic')
    e.engine('synthetic', candidate={})
    key = next(iter(e._processes))
    proc = engines.children[0]
    proc.timeout = True

    def still_owned():
        assert key in e._processes and bool(e._setup_users)

    proc.before_wait = still_owned
    e.finish_setup('synthetic')
    assert proc.calls == ['terminate', ('wait', 5), 'kill', ('wait', 5)]
    assert not proc.alive and not e._processes and not e._setup_users


def test_failed_reap_preserves_setup_slot_and_lock(engines):
    assert e.start_setup('synthetic')
    e.engine('synthetic', candidate={})
    key = next(iter(e._processes))
    proc = engines.children[0]
    proc.error = True
    with pytest.raises(RuntimeError, match='reap failure'):
        e.finish_setup('synthetic')
    assert bool(e._setup_users) and key in e._processes and proc.alive
    proc.error = False
    e.finish_setup('synthetic')


def test_second_reap_timeout_is_bounded_and_preserves_setup_slot_and_lock(engines):
    assert e.start_setup('synthetic')
    e.engine('synthetic', candidate={})
    key = next(iter(e._processes))
    proc = engines.children[0]
    proc.timeout = proc.timeout_after_kill = True
    with pytest.raises(subprocess.TimeoutExpired) as error:
        e.finish_setup('synthetic')
    assert error.value.timeout == 5
    assert proc.calls == ['terminate', ('wait', 5), 'kill', ('wait', 5)]
    assert e._processes[key][0] is proc and proc.alive and bool(e._setup_users)


@pytest.mark.usefixtures('isolated_database')
def test_catalogue_never_reports_success_when_child_cleanup_fails(engines, monkeypatch):
    client, user = account()
    e.store_provider(user['id'], dict(provider='opencode', api_key='synthetic-paid-key'))
    spawn = e.subprocess.Popen

    def child(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        proc.error = True
        return proc

    monkeypatch.setattr(e.subprocess, 'Popen', child)
    assert client.get('/api/provider/models').status_code == 500
    assert e._processes and bool(e._setup_users) and engines.children[0].alive


@pytest.mark.parametrize('failed', [False, True])
def test_replacement_waits_before_reusing_slot_and_keeps_slot_on_failure(engines, failed):
    e.engine('synthetic', candidate={'model': 'old'})
    key = next(iter(e._processes))
    proc = engines.children[0]
    proc.error = failed
    proc.before_wait = lambda: key in e._processes or pytest.fail('Slot released before reap')
    if failed:
        with pytest.raises(RuntimeError, match='reap failure'):
            e.engine('synthetic', candidate={'model': 'new'})
        assert key in e._processes and len(engines.children) == 1
    else:
        e.engine('synthetic', candidate={'model': 'new'})
        assert not proc.alive and engines.maximum == 1


@pytest.mark.parametrize('exited', [False, True])
def test_idle_or_exited_children_are_reaped_before_slot_reuse(engines, exited):
    e.engine('old', candidate={})
    key = next(iter(e._processes))
    proc = engines.children[0]
    proc.alive = not exited
    e._processes[key] = (*e._processes[key][:3], time.monotonic() - 601)
    e.engine('new', candidate={})
    assert ('wait', 5) in proc.calls and not proc.alive and key not in e._processes
    assert engines.maximum == 1


@pytest.mark.parametrize('failed', [False, True])
def test_start_timeout_reaps_child_or_retains_failed_cleanup_slot(engines, monkeypatch, failed):
    engines.health = 503
    monkeypatch.setattr(e.time, 'sleep', lambda _: None)
    spawn = e.subprocess.Popen

    def child(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        proc.error = failed
        return proc

    monkeypatch.setattr(e.subprocess, 'Popen', child)
    with pytest.raises(RuntimeError, match='reap failure' if failed else 'nicht rechtzeitig'):
        e.engine('synthetic', candidate={})
    assert bool(e._processes) == failed and engines.children[0].alive == failed


@pytest.mark.usefixtures('isolated_database')
def test_provider_change_reaps_owned_engine_before_removing_slot(engines):
    _, user = account()
    proc = Process('account')
    key = (str(user['id']), 'account', 'ordinary')
    e._processes[key] = (proc, '', '', time.monotonic())
    proc.before_wait = lambda: key in e._processes or pytest.fail('Slot released before reap')
    e.store_provider(user['id'], {'provider': 'opencode', 'model': 'opencode/free'})
    assert not proc.alive and key not in e._processes and proc.calls == ['terminate', ('wait', 5)]


@pytest.mark.parametrize('name', ['scripts/check_engine.py', 'scripts/check_engine_isolation.py',
                                'scripts/check_engine_live.py', 'tests/test_native_tools_live.py'])
def test_opt_in_checker_calls_match_current_engine_signatures_without_execution(name):
    functions = {'engine': e.engine, 'original_engine': e.engine,
                 'setup_models': e.setup_models, 'probe_model': e.probe_model}
    tree = ast.parse((Path(__file__).parents[1] / name).read_text())
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id in functions]
    assert calls
    for call in calls:
        inspect.signature(functions[call.func.id]).bind(
            *[None for arg in call.args], **{kw.arg: None for kw in call.keywords if kw.arg})


def test_default_checker_reads_metadata_without_starting_a_model(engines, capsys):
    path = Path(__file__).parents[1] / 'scripts/check_engine.py'
    assert runpy.run_path(str(path))['verified']
    assert ('GET', '/config/providers') in engines.requests
    assert all(method == 'GET' for method, _ in engines.requests)
    assert 'Inference was not tested' in capsys.readouterr().out
    assert not e._processes and not e._setup_users


@pytest.mark.parametrize('outcome,kill', [('success', False), ('success', True),
                                       ('http', False), ('exit', False)])
def test_opt_in_checker_reaps_its_child_on_success_http_failure_or_exit(engines, monkeypatch, outcome, kill):
    path = Path(__file__).parents[1] / 'scripts/check_engine.py'
    foreign = Process('native')
    foreign_key = ('other', 'account', 'native:other:hash')
    e._processes[foreign_key] = (foreign, '', '', time.monotonic())
    engines.failure = {'http': 'connect', 'exit': 'empty'}.get(outcome)
    spawn = e.subprocess.Popen

    def start(*args, **kwargs):
        proc = spawn(*args, **kwargs)
        proc.timeout = kill

        def still_owned():
            assert any(row[0] is proc for row in e._processes.values())
            assert bool(e._setup_users)

        proc.before_wait = still_owned
        return proc

    monkeypatch.setattr(e.subprocess, 'Popen', start)
    if outcome == 'success':
        assert runpy.run_path(str(path))['verified']
    else:
        error = httpx.ConnectError if outcome == 'http' else SystemExit
        with pytest.raises(error):
            runpy.run_path(str(path))
    assert len(engines.children) == 1 and not engines.children[0].alive
    assert engines.children[0].calls == ['terminate', ('wait', 5)] + (['kill', ('wait', 5)] if kill else [])
    assert set(e._processes) == {foreign_key} and foreign.alive and not foreign.calls
    assert not e._setup_users


def test_opt_in_checker_does_not_release_another_user_setup_claim(engines):
    assert e.start_setup('synthetic')
    try:
        assert runpy.run_path(str(Path(__file__).parents[1] / 'scripts/check_engine.py'))['verified']
        assert engines.children and not any(proc.alive for proc in engines.children)
        assert e._setup_users == {'synthetic'}
    finally:
        e.finish_setup('synthetic')


def test_opt_in_checker_rejects_same_user_setup_claim(engines, monkeypatch):
    identity = uuid4()
    monkeypatch.setattr('uuid.uuid4', lambda: identity)
    assert e.start_setup(identity)
    try:
        with pytest.raises(SystemExit):
            runpy.run_path(str(Path(__file__).parents[1] / 'scripts/check_engine.py'))
        assert not engines.children and e._setup_users == {str(identity)}
    finally:
        e.finish_setup(identity)


def test_different_users_discover_models_concurrently_and_same_user_stays_busy(engines, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    entered = threading.Barrier(3)
    release = threading.Event()
    cfg = dict(provider='compatible', base_url='https://models.example/v1', api_key='synthetic', model='compatible/model')
    monkeypatch.setattr(e, 'load_config', lambda _: cfg)
    monkeypatch.setattr(e, 'provider_origin_allowed', lambda _: True)

    def discover(*args):
        entered.wait(timeout=5)
        assert release.wait(timeout=5)
        return [dict(id='compatible/model')], ''

    monkeypatch.setattr(e, 'setup_models', discover)
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(e.models, user={'id': identity}) for identity in ('one', 'two')]
        try:
            entered.wait(timeout=5)
            assert e._setup_users == {'one', 'two'}
            with pytest.raises(e.HTTPException) as error:
                e.models(user={'id': 'one'})
            assert error.value.status_code == 429
        finally:
            release.set()
        assert all(call.result() == [dict(id='compatible/model')] for call in calls)
    assert not e._setup_users


@pytest.mark.parametrize('operation', ['models', 'preview', 'setup'])
def test_all_provider_entry_points_share_only_the_current_user_claim(engines, monkeypatch, operation):
    monkeypatch.setattr(e, 'load_config', lambda _: dict(provider='opencode', api_key='synthetic-paid-key'))
    assert e.start_setup('current')
    try:
        with pytest.raises(e.HTTPException) as error:
            if operation == 'models':
                e.models(user={'id': 'current'})
            elif operation == 'preview':
                e.preview_models(e.Provider(), user={'id': 'current'})
            else:
                e.setup_provider(e.Provider(), user={'id': 'current'})
        assert error.value.status_code == 429 and e._setup_users == {'current'}
        assert e.start_setup('other')
        e.finish_setup('other')
        assert e._setup_users == {'current'}
    finally:
        e.finish_setup('current')


def test_failed_cleanup_preserves_only_its_user_claim(engines):
    assert e.start_setup('synthetic')
    e.engine('synthetic', candidate={})
    engines.children[0].error = True
    with pytest.raises(RuntimeError, match='reap failure'):
        e.finish_setup('synthetic')
    assert e._setup_users == {'synthetic'}
    assert e.start_setup('other')
    e.finish_setup('other')
    assert e._setup_users == {'synthetic'}
    engines.children[0].error = False
    e.finish_setup('synthetic')


def test_image_engine_isolated_from_chat_and_setup_and_uses_stock_provider(engines):
    e.engine('synthetic', candidate={'provider': 'opencode', 'model': 'opencode/free'})
    e.engine('synthetic', candidate={'provider': 'google', 'model': 'google/gemini', 'api_key': 'image-secret', 'base_url': ''}, profile='vision')
    assert len(e._processes) == 2 and all(p.alive for p in engines.children)
    assert engines.children[1].root != engines.children[0].root
    start = engines.starts[1]
    assert start['runtime'] == {'native': None, 'vision': True}
    assert start['config'] == {'provider':'google','model':'google/gemini','api_key':'image-secret','base_url':''}
    assert e.start_setup('synthetic')
    e.finish_setup('synthetic')
    assert len(e._processes) == 1 and engines.children[1].alive
    assert e.start_setup('synthetic')
    e.finish_setup('synthetic', profile='vision')
    assert not e._processes and not engines.children[1].alive and not e._setup_users
