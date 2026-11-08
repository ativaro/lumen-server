import importlib.util
import json
from pathlib import Path
import tarfile
import pytest

spec = importlib.util.spec_from_file_location(
    "container_release", Path(__file__).resolve().parents[1] / "deploy/container_release.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_package_contains_only_fixed_images_launcher_and_public_metadata(tmp_path):
    images = {
        name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")
    }
    result = m.pack(tmp_path / "out", images, "b" * 40)
    with tarfile.open(result["archive"]) as archive:
        assert set(archive.getnames()) == {
            "lumen-server/" + n
            for n in (
                "compose.yaml",
                "lumen",
                "README.md",
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "release.json",
                "images.env",
            )
        }
        manifest = json.load(archive.extractfile("lumen-server/release.json"))
        assert manifest["images"] == images
        assert archive.getmember("lumen-server/lumen").mode == 0o755
        assert b"--build" not in archive.extractfile("lumen-server/lumen").read()
    with pytest.raises(FileExistsError):
        m.pack(tmp_path / "out", images, "b" * 40)


@pytest.mark.parametrize(
    "value",
    [
        "image:latest",
        "image@sha256:bad",
        "image@sha256:" + "a" * 64 + "\nBAD=x",
        "bad$(id)@sha256:" + "a" * 64,
    ],
)
def test_mutable_or_injected_images_are_rejected_without_output(tmp_path, value):
    images = {name: "registry.test/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")}
    images["api"] = value
    with pytest.raises(ValueError):
        m.pack(tmp_path / "out", images, "b" * 40)
    assert not (tmp_path / "out").exists()


def test_native_backend_package_resolves_with_private_shared_scratch(tmp_path,monkeypatch):
    import os
    import subprocess
    from server.container_install import prepare
    monkeypatch.setattr('server.container_install.own',lambda *_:None)
    prepare(tmp_path,origin='https://localhost:18449',bind='127.0.0.1',name='native-package',uid=os.getuid(),gid=os.getgid())
    env={**os.environ,**{'LUMEN_'+kind+'_IMAGE':'registry.test/'+kind.lower()+'@sha256:'+'a'*64 for kind in ('API','WEB','DB','REST','CODE_RUNTIME')}}
    root=Path(__file__).resolve().parents[1]
    raw=subprocess.check_output(['docker','compose','--env-file',str(tmp_path/'.env'),'-f',str(root/'deploy/container/compose.yaml'),'config','--format','json'],env=env,text=True)
    config=json.loads(raw);services=config['services'];native=services['native-backend']
    assert native['image']==services['api']['image']
    assert native['network_mode']=='service:api' and not native.get('ports')
    assert native['read_only'] and native['cap_drop']==['ALL']
    assert native['command']==['/usr/local/bin/lumen-backend','api']
    mounts=[]
    for name in ('native-backend','api','worker'):
        service=services[name]
        assert service['environment']['LUMEN_VAULT_CONNECTOR_URL']=='http://127.0.0.1:8090'
        assert service['environment']['LUMEN_COMPOSE_SCRATCH']=='/compose-scratch'
        mounts.append(next(v for v in service['volumes'] if v['target']=='/compose-scratch')['source'])
    assert len(set(mounts))==1
    volume=config['volumes'][mounts[0]]
    assert volume['driver_opts']['type']=='tmpfs'
    for name in ('worker','web'):
        assert services[name]['depends_on']['native-backend']['condition']=='service_healthy'
