"""Execution authority stays in controller-created, project-scoped templates."""
from pathlib import Path
import json
import pytest
from fastapi import HTTPException
from server.code_containers import Containers


def test_concurrent_workload_creation_reuses_one_ready_container(monkeypatch,tmp_path):
    import threading,time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from server import code_runner
    root=tmp_path/'actor/project';root.mkdir(parents=True)
    repo=SimpleNamespace(root=root,working=root/'working')
    projects=code_runner.Projects(tmp_path);entered=threading.Event();release=threading.Event();calls=[]
    class Container:
        def poll(self):return None
    def create(*args,**kwargs):
        calls.append(kwargs);entered.set();assert release.wait(3);return Container()
    projects.control=SimpleNamespace(create=create)
    monkeypatch.setattr(code_runner,'workload_request',lambda *args,**kwargs:{'ready':True})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(projects.workload,repo);assert entered.wait(1)
        second=pool.submit(projects.workload,repo);time.sleep(.1);release.set()
        assert first.result(timeout=2) is second.result(timeout=2)
    assert len(calls)==1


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


@pytest.fixture
def control(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_CODE_EXECUTION_IMAGE','registry.test/runtime@sha256:'+'a'*64)
    monkeypatch.setenv('LUMEN_CODE_ROOT',str(tmp_path))
    monkeypatch.setenv('LUMEN_CODE_STORAGE_VOLUME','private-projects')
    monkeypatch.setenv('LUMEN_CODE_NAMESPACE','lumen-test')
    monkeypatch.setenv('LUMEN_CODE_PVC','app-data')
    return Containers(tmp_path)


def test_docker_engine_mounts_only_working_and_current_profile(control,tmp_path):
    root=tmp_path/'actor'/'project';profile=root/'profiles/current'
    calls=[]
    def api(method,path,value=None,**kw):
        calls.append((method,path,value))
        if path.startswith('/networks/') and method=='GET':return {'Containers':{}}
        if path.endswith('/json'):return {'NetworkSettings':{'Networks':{'project-test':{'IPAddress':'172.22.0.3'}}}}
    control.api=api;control.network=lambda root:'project-test'
    result=control.create(root,['python','/runner/code_engine.py'],{'ONLY_THIS':'value'},mode='plan',profile=profile)
    spec=next(v for m,p,v in calls if p.startswith('/containers/create'))
    assert result.address=='172.22.0.3'
    assert spec['Env']==['ONLY_THIS=value'] and spec['User']=='10001:10001'
    host=spec['HostConfig']
    assert host['CapDrop']==['ALL'] and host['ReadonlyRootfs']
    assert host['SecurityOpt']==['no-new-privileges:true']
    assert [(m['Target'],m['ReadOnly']) for m in host['Mounts']]==[(str(root/'working'),True),(str(profile),False)]
    assert all(m['Source']=='private-projects' for m in host['Mounts'])
    assert all('/saved' not in m['Target'] and 'docker.sock' not in m['Target'] for m in host['Mounts'])


def test_kubernetes_regular_pod_has_no_credentials_or_host_exceptions(control,tmp_path,monkeypatch):
    monkeypatch.setenv('LUMEN_CODE_IMAGE_PULL_SECRET','private-registry')
    monkeypatch.setenv('LUMEN_CODE_RESOURCES',json.dumps({'build':{'limits':{'memory':'512Mi'}},'engine':{'limits':{'memory':'1Gi'}}}))
    monkeypatch.setenv('LUMEN_CODE_NODE_NAME','node-test')
    monkeypatch.setenv('LUMEN_CODE_POD_NAME','lumen-app-0')
    monkeypatch.setenv('LUMEN_CODE_POD_UID','synthetic-controller-uid')
    control.backend='kubernetes';calls=[]
    def api(method,path,value=None,**kw):
        calls.append((method,path,value))
        if method=='GET' and '/networkpolicies/' in path:return None
        if method=='GET':return {'status':{'phase':'Running','podIP':'10.1.2.3'}}
    control.api=api
    root=tmp_path/'actor/project'
    result=control.create(root,['python','/runner/code_workload.py'],{})
    pod=next(v for m,p,v in calls if m=='POST' and p.endswith('/pods'))['spec']
    assert result.address=='10.1.2.3' and pod['automountServiceAccountToken'] is False
    assert not set(pod)&{'hostPID','hostIPC','hostNetwork','nodeName'}
    assert pod['affinity']['nodeAffinity']['requiredDuringSchedulingIgnoredDuringExecution']['nodeSelectorTerms'][0]['matchFields'][0]['values']==['node-test']
    created=next(v for m,p,v in calls if m=='POST' and p.endswith('/pods'))
    assert created['metadata']['ownerReferences'][0]['uid']=='synthetic-controller-uid'
    assert pod['securityContext']['seccompProfile']=={'type':'RuntimeDefault'}
    container=pod['containers'][0]
    assert container['resources']=={'limits':{'memory':'512Mi','ephemeral-storage':'128Mi'},'requests':{'ephemeral-storage':'16Mi'}}
    assert container['securityContext']['capabilities']=={'drop':['ALL']}
    assert not container['securityContext']['allowPrivilegeEscalation']
    assert pod['imagePullSecrets']==[{'name':'private-registry'}]
    assert [(m['mountPath'],m['readOnly']) for m in container['volumeMounts'] if m['name']=='projects']==[
        (str(root/'working'),False),(str(root/'shell-home'),False),(str(root/'shell-tmp'),False),(str(root/'jobs'/'build'),False)]
    assert all('secret' not in volume and 'hostPath' not in volume for volume in pod['volumes'])
    policy=next(v['spec'] for m,p,v in calls if m=='POST' and p.endswith('/networkpolicies'))
    assert policy['policyTypes']==['Ingress','Egress']
    assert policy['ingress'][0]['from'][0]['podSelector']==policy['podSelector']


def test_symlink_and_foreign_profile_never_become_mounts(control,tmp_path):
    root=tmp_path/'actor/project';root.mkdir(parents=True)
    external=tmp_path/'other-profile';external.mkdir()
    (root/'working').symlink_to(external,target_is_directory=True)
    with pytest.raises(HTTPException):control.mounts(root)
    (root/'working').unlink()
    with pytest.raises(HTTPException):control.mounts(root,profile=external)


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


def test_two_installations_never_share_a_project_network(control,tmp_path):
    root=tmp_path/'same-actor/same-entry'
    first=control.labels(root)['lumen-project']
    control.owner='second-installation'
    assert control.labels(root)['lumen-project']!=first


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
