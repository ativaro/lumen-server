"""Execution authority stays in controller-created, project-scoped templates."""
from pathlib import Path
import json
import pytest
from fastapi import HTTPException
from server.code_containers import Containers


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
    assert container['resources']=={'limits':{'memory':'512Mi'}}
    assert container['securityContext']['capabilities']=={'drop':['ALL']}
    assert not container['securityContext']['allowPrivilegeEscalation']
    assert pod['imagePullSecrets']==[{'name':'private-registry'}]
    assert [(m['mountPath'],m['readOnly']) for m in container['volumeMounts'] if m['name']=='projects']==[
        (str(root/'working'),False),(str(root/'shell-home'),False),(str(root/'shell-tmp'),False)]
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
