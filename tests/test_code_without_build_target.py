"""Opening and editing a project never provisions an execution environment."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.code_runner import Projects


def test_truncated_native_response_cannot_be_reported_as_completed():
    from server.code_native_turns import completed_answer
    reply=dict(info=dict(finish='length'),parts=[dict(type='text',text='Incomplete source'),dict(type='reasoning',text='More planning')])
    with pytest.raises(RuntimeError,match='nicht abgeschlossen'):completed_answer(reply)
    reply['info']['finish']='stop'
    assert completed_answer(reply)=='Incomplete source'


@pytest.mark.parametrize('parts', [[], [{'type': 'reasoning', 'text': 'Internal reasoning'}], [{'type': 'text', 'text': '  \n'}], [{'type': 'tool', 'state': {'status': 'completed'}}], [{'type': 'text', 'text': 'Synthetic context', 'synthetic': True}]])
def test_native_response_without_public_answer_is_not_completed(parts):
    from server.code_native_turns import completed_answer
    with pytest.raises(RuntimeError, match='keine abschließende Antwort'):
        completed_answer(dict(info=dict(finish='stop'), parts=parts))


@pytest.fixture
def project(tmp_path):
    projects=Projects(tmp_path)
    repo=projects.project(str(uuid4()),str(uuid4()))
    repo.create()
    return projects,repo


def test_unconfigured_project_is_editable_and_exportable_without_execution(project):
    projects,repo=project
    with patch('server.code_runner.subprocess.Popen',side_effect=AssertionError('No execution target')):
        assert projects.execution(repo)==dict(target='',available=False,mcp=[],items=[])
        repo.write('index.html',[b'<h1>Real app</h1>'],expected=None)
        data=b''.join(projects.archive(repo,'.'))
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            assert archive.extractfile('index.html').read()==b'<h1>Real app</h1>'


@pytest.mark.parametrize('target',['','local'])
def test_missing_and_retired_targets_never_execute(project,target):
    projects,repo=project
    (repo.root/'.execution.json').write_text(json.dumps(dict(target=target)))
    assert projects.execution(repo)['target']==''
    with patch('server.code_runner.subprocess.Popen',side_effect=AssertionError('Unexpected local execution')):
        with pytest.raises(HTTPException) as error:projects.run(repo,'touch forbidden')
    assert error.value.status_code==409
    assert not (repo.working/'forbidden').exists()


def test_local_is_not_a_selectable_execution_target(project):
    projects,repo=project
    with pytest.raises(HTTPException) as error:projects.execution(repo,'local')
    assert error.value.status_code==403


def test_revoked_target_does_not_block_file_access_or_select_a_replacement(project):
    projects,repo=project
    (repo.root/'.execution.json').write_text(json.dumps(dict(target='revoked')))
    assert projects.execution(repo)==dict(target='revoked',available=False,mcp=[],items=[])
    repo.write('kept.txt',[b'editable'],expected=None)
    assert repo.read('kept.txt')==b'editable'


def test_engine_starts_in_existing_service_without_workload_or_inherited_secrets(project,monkeypatch,engine_sdk):
    projects,repo=project
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','must-not-inherit')
    process=SimpleNamespace(poll=lambda:None)
    with patch.object(projects,'workload',side_effect=AssertionError('Build workload started')):
        with patch('server.code_runner.subprocess.Popen',return_value=process) as launch:
            with patch.object(projects,'engine_request',return_value=io.BytesIO()):
                engine=projects.start(repo,{'permission':{'*':'allow'}})
    args,kwargs=launch.call_args
    assert args[0][1].endswith('code_engine.py')
    assert (engine['profile'] / 'config/opencode/node_modules').resolve() == engine_sdk / 'node_modules'
    assert kwargs['close_fds'] and kwargs['start_new_session'] and kwargs['cwd']==repo.working
    assert 'LUMEN_CODE_RUNTIME_TOKEN' not in kwargs['env']
    assert 'LUMEN_CODE_WORKLOAD_URL' not in kwargs['env']
    assert json.loads(kwargs['env']['OPENCODE_CONFIG_CONTENT'])['permission']['bash']=='deny'
    assert engine['process'].address=='127.0.0.1'


def test_slow_engine_metadata_never_blocks_project_operations(project):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    projects,repo=project
    entered=threading.Event();release=threading.Event()
    class Response(io.BytesIO):
        def read(self,*args):
            entered.set();assert release.wait(3)
            return super().read(*args)
    engine=dict(session_id='ses_saved',profile=repo.root/'profiles'/'own')
    info=dict(id='ses_saved',time=dict(updated=1))
    with patch.object(projects,'engine_request',return_value=Response(json.dumps(info).encode())) as request:
        with ThreadPoolExecutor(max_workers=2) as pool:
            remember=pool.submit(projects.remember,repo,engine)
            assert entered.wait(1)
            try:
                assert pool.submit(projects.scope,repo).result(timeout=.5)['mode']=='build'
            finally:release.set()
            remember.result(timeout=1)
    assert request.call_args.kwargs['timeout']==10


def test_replacing_an_engine_does_not_wait_for_its_retired_broker(project, engine_sdk):
    projects,repo=project
    projects.engines[str(repo.root)]=dict(profile=repo.root/'profiles/old',
        process=SimpleNamespace(poll=lambda:None),port=12341,session_id='ses_previous')
    with patch.object(projects,'remember',side_effect=AssertionError('Retired provider contacted')):
        with patch.object(projects,'stop_engine'):
            with patch('server.code_runner.subprocess.Popen',return_value=SimpleNamespace(poll=lambda:None)):
                with patch.object(projects,'engine_request',return_value=io.BytesIO()):
                    projects.start(repo,{},new_profile=True)


@pytest.mark.parametrize('mode', ['plan', 'build'])
def test_native_code_uses_normal_shared_skills_without_execution_grants(monkeypatch, mode):
    from contextlib import contextmanager
    from unittest.mock import MagicMock
    from server import engine, native_tools, code_native_turns as turns
    seen = {}
    class Opened(Exception): pass
    turn = dict(entry_id=uuid4(), mode=mode, session_id='ses_skilltest')
    db = MagicMock()
    db.__enter__.return_value.execute.return_value.fetchone.return_value = turn
    monkeypatch.setattr(turns, 'connection', lambda *a: db)
    monkeypatch.setattr(turns, 'task_origin', lambda *a: None)
    monkeypatch.setattr(turns, 'session_materials', lambda *a, **k: [])
    monkeypatch.setattr(engine, 'load_config', lambda *a: dict(model='test/model', base_url='https://provider.test/v1'))
    @contextmanager
    def binding(*a, **k):
        yield dict(port=1234, url='http://127.0.0.1:1234/mcp', token='synthetic', remote_mcp={})
    monkeypatch.setattr(native_tools, 'binding', binding)
    def runtime(actor, entry, method, action, payload=None):
        if action == 'execution': return dict(available=False, target='', items=[])
        assert action == 'open'
        seen.update(payload['configuration'])
        raise Opened()
    monkeypatch.setattr(turns, 'runtime', runtime)
    with pytest.raises(Opened):
        turns.process(dict(id=uuid4(), actor_id=uuid4(), attachments=[], prompt='Edit the real file'), lambda: None, lambda *a: None)
    assert seen['skills']['paths'] == ['/runner/skills/lumen-code', '/runner/skills/lumen-service-access', '/runner/skills/lumen-browser']
    for path in seen['skills']['paths']:
        name=path.rsplit('/', 1)[1]
        assert (Path('server/skills') / name / 'SKILL.md').is_file()
    assert seen['permission']['bash'] == 'deny'
    assert seen['permission']['external_directory'] == 'deny'
    if mode == 'plan': assert seen['permission']['edit'] == 'deny'
    assert 'lumen-code' in seen['agent']['lumen-code']['prompt']
    assert 'public progress' in seen['agent']['lumen-code']['prompt']
    assert 'final answer' in seen['agent']['lumen-code']['prompt']
