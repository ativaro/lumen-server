"""Project authority and execution remain separate from application infrastructure."""
from pathlib import Path
import pytest
from fastapi import HTTPException


def test_cancelled_authority_acquisition_releases_its_late_transaction():
    import asyncio,threading
    from contextlib import ExitStack,contextmanager
    from server.code_runtime_api import retain_authority
    entered=threading.Event();allow=threading.Event();released=threading.Event()
    @contextmanager
    def guard():
        entered.set();assert allow.wait(3)
        try:yield 'acquired'
        finally:released.set()
    async def run():
        stack=ExitStack();pending=asyncio.create_task(retain_authority(stack,guard()))
        assert await asyncio.to_thread(entered.wait,1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):await pending
        stack.close();allow.set()
        assert await asyncio.to_thread(released.wait,2)
    asyncio.run(run())


def test_project_git_config_cannot_run_a_controller_command(tmp_path):
    from server.code_runner import Projects
    from uuid import uuid4
    projects=Projects(tmp_path)
    repo=projects.project(str(uuid4()),str(uuid4()));repo.create()
    repo.write('.git/config',[b'[core]\n hooksPath=/tmp\n[filter "evil"]\n clean=touch '+str(tmp_path/'unexpected').encode()+b'\n'],expected=None)
    repo.write('.gitattributes',[b'* filter=evil\n'],expected=None)
    repo.write('real.txt',[b'project file'],expected=None)
    repo.apply(repo.head())
    assert not (tmp_path/'unexpected').exists()
    assert repo.read('real.txt')==b'project file'


def test_large_diff_is_paged_and_git_can_be_cancelled_without_a_file_size_rule(tmp_path):
    import threading,time
    from server.code_runner import Projects
    from uuid import uuid4
    projects=Projects(tmp_path)
    repo=projects.project(str(uuid4()),str(uuid4()));repo.create()
    repo.write('large.txt',[b'x'*1048576 for _ in range(12)],expected=None)
    tree=repo.tree()
    page=repo.diff(tree)
    assert len(page['output'])<=65536 and page['next']==65536
    assert repo.diff(tree,offset=page['next'])['output']
    length=0
    for chunk in repo.diff_stream(tree):
        assert len(chunk)<=65536;length+=len(chunk)
    assert length>12*1048576 and repo.read('large.txt')==b'x'*(12*1048576)
    errors=[]
    def slow():
        try:projects.execute(['git','-c','alias.waiting=!sleep 60','waiting'],repo.working)
        except HTTPException as error:errors.append(error.status_code)
    thread=threading.Thread(target=slow);thread.start()
    deadline=time.monotonic()+5
    while not projects.git_processes.get(str(repo.root)) and time.monotonic()<deadline:time.sleep(.01)
    projects.cancel_git(repo.root);thread.join(timeout=5)
    assert not thread.is_alive() and errors==[409]
    assert repo.head() and not projects.git_processes.get(str(repo.root))


@pytest.mark.parametrize('timeout',[False,True])
def test_git_stop_tolerates_an_already_exited_process_group(monkeypatch,timeout):
    import subprocess
    from types import SimpleNamespace
    from server import code_git
    waits=[]
    def wait(timeout=None):
        waits.append(timeout)
        if timeout and len(waits)==1 and delayed:raise subprocess.TimeoutExpired('git',timeout)
        return 0
    delayed=timeout
    monkeypatch.setattr(code_git.os,'killpg',lambda *_:(_ for _ in ()).throw(ProcessLookupError()))
    code_git.stop(SimpleNamespace(pid=123,poll=lambda:None,wait=wait))
    assert waits==([5,None] if timeout else [5])


def test_git_registry_is_released_even_if_abort_cleanup_fails(monkeypatch,tmp_path):
    import io,threading
    from types import SimpleNamespace
    from server import code_git
    class Child:
        stdout=io.BytesIO()
    child=Child()
    monkeypatch.setattr(code_git.subprocess,'Popen',lambda *a,**k:child)
    monkeypatch.setattr(code_git,'stop',lambda *_:(_ for _ in ()).throw(OSError('synthetic abort failure')))
    projects=SimpleNamespace(root=tmp_path,lock=threading.RLock(),git_processes={})
    root=tmp_path/'actor/project';root.mkdir(parents=True)
    with pytest.raises(OSError):
        with code_git.process(projects,['git','status'],root):pass
    assert not projects.git_processes and child.stdout.closed
