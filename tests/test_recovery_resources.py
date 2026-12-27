"""Operator recovery never reuses an occupied proxy subnet or fills its scratch disk."""
import importlib.util
import io
import ipaddress
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

spec = importlib.util.spec_from_file_location('recovery_limits', Path(__file__).parents[1]/'deploy/recovery.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def test_candidate_proxy_avoids_retained_networks_and_keeps_trusted_peer(monkeypatch):
    monkeypatch.setattr(recovery, 'host_networks', lambda: [ipaddress.ip_network('172.17.0.0/16')])
    def run(args, **kwargs):
        if args[1:3] == ['network', 'ls']: return 'old-proxy\ndefault'
        assert args[1:3] == ['network', 'inspect']
        return json.dumps([{'IPAM': {'Config': [{'Subnet': '172.16.0.0/16'}, {'Subnet': '172.30.94.0/29'}, {'Subnet': 'fd00::/64'}]}}])
    monkeypatch.setattr(recovery, 'run', run)
    plan = recovery.proxy_network()
    subnet = ipaddress.ip_network(plan['networks']['proxy']['ipam']['config'][0]['subnet'])
    assert not subnet.overlaps(ipaddress.ip_network('172.16.0.0/16'))
    assert not subnet.overlaps(ipaddress.ip_network('172.17.0.0/16'))
    assert not subnet.overlaps(ipaddress.ip_network('172.30.94.0/29'))
    api, web = plan['services']['api'], plan['services']['web']
    assert ipaddress.ip_address(api['networks']['proxy']['ipv4_address']) in subnet
    assert api['environment']['FORWARDED_ALLOW_IPS'] == web['networks']['proxy']['ipv4_address']
    assert plan['networks']['proxy']['internal'] is True


def test_image_override_preserves_candidate_network_and_other_settings(tmp_path):
    plan = {'services': {'api': {'environment': {'FORWARDED_ALLOW_IPS': '172.20.0.2'}, 'networks': {'proxy': {'ipv4_address': '172.20.0.3'}}}}, 'networks': {'proxy': {'internal': True}}}
    recovery.save_override(tmp_path, plan)
    recovery.save_override(tmp_path, {'services': {'api': {'image': 'candidate-app'}, 'worker': {'image': 'candidate-app'}}})
    actual = json.loads((tmp_path/'compose.override.yaml').read_text())
    assert actual['networks'] == plan['networks']
    assert actual['services']['api']['environment'] == plan['services']['api']['environment']
    assert actual['services']['api']['image'] == 'candidate-app'


def test_low_scratch_space_rejected_before_stopping_services(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, 'ROOT', tmp_path)
    monkeypatch.setattr(recovery, 'restic', lambda _: Mock())
    monkeypatch.setattr(recovery, 'run', lambda *a, **kw: '')
    monkeypatch.setattr(recovery, 'backup_size', lambda: 2*1024**3)
    monkeypatch.setattr(recovery.shutil, 'disk_usage', lambda _: SimpleNamespace(total=20*1024**3, free=2*1024**3))
    commands=[]
    monkeypatch.setattr(recovery, 'compose', lambda *a, **kw: commands.append(a) or '0')
    scratch=tmp_path/'second-disk'; scratch.mkdir()
    with pytest.raises(ValueError, match='space'):
        recovery.backup(SimpleNamespace(init=False, scratch_dir=str(scratch)))
    assert not any(c[0] == 'stop' for c in commands)
    assert not list(scratch.iterdir())


def test_capture_stops_before_crossing_scratch_reserve(tmp_path, monkeypatch):
    output=io.BytesIO()
    process=Mock(); process.stdout=io.BytesIO(b'x'*4096); process.returncode=0
    monkeypatch.setattr(recovery.subprocess, 'Popen', Mock(return_value=process))
    monkeypatch.setattr(recovery.shutil, 'disk_usage', lambda _: SimpleNamespace(free=8192))
    output.name=str(tmp_path/'bundle')
    with pytest.raises(ValueError, match='space'):
        recovery.run(['synthetic-command'], output=output, reserve_bytes=8192)
    assert output.getvalue() == b''
    process.kill.assert_called_once(); process.wait.assert_called()


def test_capture_writes_with_headroom_and_reports_child_failure(tmp_path):
    import sys
    with (tmp_path/'captured').open('wb') as output:
        recovery.run([sys.executable,'-c','print("synthetic")'], output=output, reserve_bytes=1)
    assert (tmp_path/'captured').read_bytes() == b'synthetic\n'
    with (tmp_path/'failed').open('wb') as output:
        with pytest.raises(RuntimeError, match='exit 7'):
            recovery.run([sys.executable,'-c','raise SystemExit(7)'], output=output, reserve_bytes=1)


def test_restore_sets_isolated_network_before_create(tmp_path, monkeypatch):
    import tarfile
    bundle=tmp_path/'bundle';bundle.mkdir()
    source=tmp_path/'source';source.mkdir();(source/'.gitignore').write_text('.env\n')
    (source/'compose.yaml').write_text('services: {}\n')
    (source/'compose.override.yaml').write_text('{"services":{"api":{"image":"previous-update-app"}}}')
    with tarfile.open(bundle/'source.tar','w') as archive:
        for name in ('.gitignore', 'compose.yaml', 'compose.override.yaml'):
            archive.add(source/name, arcname=name)
    (bundle/'server.env').write_text('SYNTHETIC=true\n');(bundle/'database.dump').touch()
    for name in recovery.VOLUMES:(bundle/(name+'.tar')).touch()
    manifest={'format':1,'commit':'synthetic','files':{p.name:recovery.digest(p) for p in bundle.iterdir()}}
    (bundle/'manifest.json').write_text(json.dumps(manifest))
    def restic(*args):
        if args[0]=='restore':
            import shutil
            shutil.copytree(bundle,Path(args[-1])/'bundle')
    monkeypatch.setattr(recovery,'restic',lambda _:restic)
    real_run=recovery.run
    def run(args,**kwargs):
        if args[0]=='git':return real_run(args,**kwargs)
        if args[1:3]==['network','ls']:return 'old'
        if args[1:3]==['network','inspect']:return json.dumps([{'IPAM':{'Config':[{'Subnet':'172.30.94.0/29'}]}}])
        return ''
    monkeypatch.setattr(recovery,'run',run)
    destination=tmp_path/'candidate';seen=[]
    def compose(*args,**kwargs):
        if 'create' in args:
            config=json.loads((destination/'compose.override.yaml').read_text())
            assert config['networks']['proxy']['ipam']['config'][0]['subnet'] != '172.30.94.0/29'
            seen.append(config)
        return 'synthetic-container' if 'ps' in args else ''
    monkeypatch.setattr(recovery,'compose',compose)
    recovery.restore(SimpleNamespace(destination=str(destination),project='candidate',snapshot='latest'))
    assert len(seen)==1
    assert '/compose.override.yaml' in (destination/'.git/info/exclude').read_text()
    assert real_run(['git', 'ls-files', '--', 'compose.override.yaml'], cwd=destination) == ''
    assert 'COMPOSE_PROJECT_NAME=candidate' in (destination/'.env').read_text()


def test_compose_resolves_one_candidate_subnet_and_keeps_proxy_alias(tmp_path):
    import os,shutil,subprocess
    if not shutil.which('docker'):pytest.skip('Docker Compose CLI unavailable')
    root=Path(__file__).parents[1]
    recovery.save_override(tmp_path,{'networks':{'proxy':{'internal':True,'ipam':{'config':[{'subnet':'172.21.0.0/29'}]}}},'services':{'api':{'environment':{'FORWARDED_ALLOW_IPS':'172.21.0.2'},'networks':{'proxy':{'ipv4_address':'172.21.0.3'}}},'web':{'networks':{'proxy':{'ipv4_address':'172.21.0.2'}}}}})
    env=dict(os.environ,LUMEN_DB_PASSWORD='synthetic',LUMEN_SECRET_KEY='synthetic',LUMEN_SETUP_TOKEN='synthetic')
    result=subprocess.run(['docker','compose','--env-file','/dev/null','-p','synthetic-candidate','-f',str(root/'compose.yaml'),'-f',str(tmp_path/'compose.override.yaml'),'config','--format','json'],env=env,capture_output=True,text=True,timeout=10,check=True)
    config=json.loads(result.stdout)
    assert config['networks']['proxy']['ipam']['config']==[{'subnet':'172.21.0.0/29'}]
    assert config['networks']['proxy']['name']=='synthetic-candidate_proxy'
    assert config['services']['api']['networks']['proxy']['aliases']==['lumen-proxy-api']
    assert config['services']['api']['environment']['FORWARDED_ALLOW_IPS']=='172.21.0.2'


def test_host_routes_include_lan_and_vpn_but_not_default(tmp_path, monkeypatch):
    import socket,struct
    def encoded(value):return format(struct.unpack('=I',socket.inet_aton(value))[0],'08X')
    path=tmp_path/'route'
    path.write_text('Iface Destination Gateway Flags RefCnt Use Metric Mask\n' +
      f'eth0 {encoded("0.0.0.0")} 00000000 0003 0 0 0 {encoded("0.0.0.0")}\n' +
      f'eth0 {encoded("172.16.0.0")} 00000000 0001 0 0 0 {encoded("255.255.255.0")}\n' +
      f'vpn0 {encoded("172.20.0.0")} 00000000 0001 0 0 0 {encoded("255.252.0.0")}\n')
    monkeypatch.setattr(recovery,'Path',lambda _:path)
    assert recovery.host_networks()==[ipaddress.ip_network('172.16.0.0/24'),ipaddress.ip_network('172.20.0.0/14')]


def test_the_fetched_engine_is_cut_out_of_the_copy_and_nothing_else_changes(tmp_path):
    path, kept = tmp_path / 'app.tar', {'./drive/' + 'n' * 180: b'long name', './code-runtime/token': b'key',
                                        './code-runtime/engineer': b'another folder', './z': bytes(3000000)}
    with tarfile.open(path, 'w', format=tarfile.PAX_FORMAT) as archive:
        for name, data in [('./code-runtime/engine/2.4.6/opencode', bytes(2000001)), *kept.items()]:
            member = tarfile.TarInfo(name)
            member.size, member.uid, member.mode = len(data), 10001, 0o640
            archive.addfile(member, io.BytesIO(data))
    recovery.leave_out(path, 'code-runtime/engine')
    with tarfile.open(path) as archive:
        assert {m.name: archive.extractfile(m).read() for m in archive} == kept
        assert {(m.uid, m.mode) for m in archive} == {(10001, 0o640)}
    assert path.stat().st_size < 3100000
    once = path.read_bytes()
    recovery.leave_out(path, 'code-runtime/engine')
    assert path.read_bytes()[:len(once)] == once
