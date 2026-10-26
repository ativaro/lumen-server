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


@pytest.fixture
def project(tmp_path):
    projects=Projects(tmp_path)
    repo=projects.project(str(uuid4()),str(uuid4()))
    repo.create()
    return projects,repo


def test_unconfigured_project_is_editable_and_exportable_without_execution(project):
    projects,repo=project
    with patch('server.code_runner.subprocess.Popen',side_effect=AssertionError('No execution target')):
        assert projects.execution(repo)==dict(target='',available=False,items=[])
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
    assert projects.execution(repo)==dict(target='revoked',available=False,items=[])
    repo.write('kept.txt',[b'editable'],expected=None)
    assert repo.read('kept.txt')==b'editable'


def test_engine_starts_in_existing_service_without_workload_or_inherited_secrets(project,monkeypatch):
    projects,repo=project
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','must-not-inherit')
    process=SimpleNamespace(poll=lambda:None)
    with patch.object(projects,'workload',side_effect=AssertionError('Build workload started')):
        with patch('server.code_runner.subprocess.Popen',return_value=process) as launch:
            with patch.object(projects,'engine_request',return_value=io.BytesIO()):
                engine=projects.start(repo,{'permission':{'*':'allow'}})
    args,kwargs=launch.call_args
    assert args[0][1].endswith('code_engine.py')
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


def test_replacing_an_engine_does_not_wait_for_its_retired_broker(project):
    projects,repo=project
    projects.engines[str(repo.root)]=dict(profile=repo.root/'profiles/old',
        process=SimpleNamespace(poll=lambda:None),port=12341,session_id='ses_previous')
    with patch.object(projects,'remember',side_effect=AssertionError('Retired provider contacted')):
        with patch.object(projects,'stop_engine'):
            with patch('server.code_runner.subprocess.Popen',return_value=SimpleNamespace(poll=lambda:None)):
                with patch.object(projects,'engine_request',return_value=io.BytesIO()):
                    projects.start(repo,{},new_profile=True)
