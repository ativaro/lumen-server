"""Managed targets never expose private keys or bypass per-owner/host verification."""
import json
import os
from pathlib import Path
from uuid import uuid4
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_code_external_execution import ssh_target
from server import code_ssh_registry as registry, code_ssh


@pytest.fixture
def managed(tmp_path, monkeypatch):
    monkeypatch.setenv('LUMEN_CODE_ROOT', str(tmp_path))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', 'synthetic-runtime-key-'*3)
    host=Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH).decode()
    return dict(title='Testrechner',owner=str(uuid4()),hostname='127.0.0.1',port=22,user='builder',root='/srv/builds',host_key=host)


def test_key_is_encrypted_and_unreleased_target_is_not_visible(managed):
    created=registry.create(managed)
    raw=(registry.directory()/(created['id']+'.json')).read_text()
    assert 'secret' not in created and 'PRIVATE KEY' not in raw
    assert registry.targets(created['owner'])=={}
    assert registry.listing()==[created]
    assert registry.directory().stat().st_mode & 0o077==0
    assert (registry.directory()/(created['id']+'.json')).stat().st_mode & 0o077==0


def test_checked_activation_is_owner_bound_and_revocable(managed,monkeypatch):
    row=registry.create(managed)
    seen=[]
    def probe(settings,identity):
        seen.append(settings)
        config=Path(settings['config']).read_text()
        assert 'HostKeyAlias '+identity in config and 'IdentitiesOnly yes' in config
        key=config.split('IdentityFile ')[1].splitlines()[0]
        assert 'OPENSSH PRIVATE KEY' in Path(key).read_text()
        return dict(target=identity,ready=True)
    monkeypatch.setattr(code_ssh,'probe_target',probe)
    active=registry.check(row['id'],1,activate=True)['target']
    assert active['enabled'] and active['revision']==2
    assert set(registry.targets(row['owner']))=={row['id']}
    assert registry.targets(str(uuid4()))=={}
    with pytest.raises(ValueError):registry.remove(row['id'],1)
    assert registry.remove(row['id'],2)==row['owner']
    assert registry.targets(row['owner'])=={}
    with pytest.raises(FileNotFoundError):Path(seen[0]['config']).read_text()


def test_changed_or_failed_probe_never_grants_access(managed,monkeypatch):
    row=registry.create(managed)
    monkeypatch.setattr(code_ssh,'probe_target',lambda *_:dict(ready=False))
    with pytest.raises(ValueError):registry.check(row['id'],1,activate=True)
    assert not registry.read(row['id'])['enabled']
    def changed(*_):
        value=registry.read(row['id']);value['revision']=2;registry.save(value)
        return dict(ready=True)
    monkeypatch.setattr(code_ssh,'probe_target',changed)
    with pytest.raises(ValueError):registry.check(row['id'],1,activate=True)
    assert not registry.read(row['id'])['enabled']


@pytest.mark.parametrize('field,value',[('hostname','host\nProxyCommand evil'),('user','root\nHost *'),('root','/srv/../etc'),('host_key','not a public key'),('port',True)])
def test_rejects_injected_or_invalid_configuration(managed,field,value):
    with pytest.raises(ValueError):registry.create(managed|{field:value})
    assert registry.listing()==[]


def test_memory_key_files_cannot_be_modified(managed):
    row=registry.read(registry.create(managed)['id'])
    settings=registry.target(row)
    with pytest.raises(OSError):
        with open(settings['config'],'wb') as output:output.write(b'Host evil')


def test_real_ssh_with_memory_only_key(ssh_target, monkeypatch, tmp_path):
    import getpass, re, subprocess
    config=(tmp_path/'ssh.conf').read_text()
    port=int(re.search(r'Port (\d+)',config)[1])
    root=tmp_path/'managed';root.mkdir();monkeypatch.setenv('LUMEN_CODE_ROOT',str(root))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','synthetic-runtime-key-'*3)
    row=registry.create(dict(title='Real synthetic target',owner=str(uuid4()),hostname='127.0.0.1',port=port,user=getpass.getuser(),root=str(tmp_path/'remote'),host_key=(tmp_path/'host.pub').read_text()))
    with (tmp_path/'identity.pub').open('a') as f:f.write('\n'+row['public_key']+'\n')
    result=registry.check(row['id'],1,activate=True)
    assert result['report']['ready']
    target=registry.targets(row['owner'])[row['id']]
    output=subprocess.check_output(['ssh',*code_ssh.arguments(target),'printf ready'],text=True)
    assert output=='ready'
    registry.remove(row['id'],2)
    assert not registry.targets(row['owner'])


def test_actual_project_sandbox_cannot_read_controller_keys(managed,tmp_path):
    import subprocess,sys
    row=registry.read(registry.create(managed)['id'])
    settings=registry.target(row)
    config=Path(settings['config']).read_text()
    private=config.split('IdentityFile ')[1].splitlines()[0]
    own=tmp_path/'project';own.mkdir()
    script=f'''from server.sandbox import restrict
import sys
restrict({str(own)!r},sys.executable,0,network=False)
for path in [{private!r},{settings['config']!r}]:
 try:open(path).read()
 except PermissionError:continue
 raise AssertionError('Controller key accessible')
print('Project sandbox denied controller keys')
'''
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,close_fds=True)
    assert result.returncode==0,result.stderr
    assert 'denied controller keys' in result.stdout


def test_managed_target_executes_and_returns_files_without_a_static_config(ssh_target,monkeypatch,tmp_path):
    import getpass,re,io
    from server.code_runner import Projects
    from server.code_workload_client import Process
    monkeypatch.setenv('LUMEN_CODE_ROOT',str(tmp_path))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN','synthetic-runtime-key-'*3)
    monkeypatch.delenv('LUMEN_CODE_SSH_TARGETS')
    port=int(re.search(r'Port (\d+)',(tmp_path/'ssh.conf').read_text())[1])
    row=registry.create(dict(title='Job target',owner=ssh_target.root.parent.name,hostname='127.0.0.1',port=port,user=getpass.getuser(),root=str(tmp_path/'remote'),host_key=(tmp_path/'host.pub').read_text()))
    with (tmp_path/'identity.pub').open('a') as f:f.write('\n'+row['public_key']+'\n')
    registry.check(row['id'],1,activate=True)
    (ssh_target.root/'.execution.json').write_text(json.dumps({'target':row['id']}))
    (ssh_target.root/'.ready').write_text('fixture')
    projects=Projects(tmp_path);output=io.BytesIO()
    identity=projects.run(ssh_target,'test -z "$LUMEN_CODE_RUNTIME_TOKEN" && printf safe > result.txt && printf complete')
    box=projects.job(ssh_target,identity)['process'].box
    try:
        assert Process(box,identity,output).wait(timeout=20)==0,output.getvalue()
        assert output.getvalue()==b'complete'
        assert (ssh_target.working/'result.txt').read_text()=='safe'
        registry.remove(row['id'],2)
    finally:box['service'].terminate()


def test_browser_opt_in_and_revocation_replaces_cached_target(managed,monkeypatch):
    row=registry.create(managed)
    monkeypatch.setattr(code_ssh,'probe_target',lambda *_:dict(ready=True))
    row=registry.check(row['id'],1,activate=True)['target']
    assert not registry.targets(row['owner'])[row['id']].get('browser')
    program={'title':'Browser','command':['/home/test/lumen-browser']}
    row=registry.browser(row['id'],row['revision'],program)
    assert registry.targets(row['owner'])[row['id']]['browser']==program
    with pytest.raises(ValueError):registry.browser(row['id'],row['revision']-1,None)
    row=registry.browser(row['id'],row['revision'],None)
    assert not registry.targets(row['owner'])[row['id']].get('browser')
