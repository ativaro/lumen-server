from server import memory_retrieval as retrieval, memory_install


def ready(path):
    for name in ("env/bin/python", "model/model.onnx", "model/tokenizer.json"):
        file = path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()


def test_default_uses_bundle_but_preserves_existing_and_explicit_environments(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    ready(bundle)
    data = tmp_path / "data"
    legacy = data / "memory-search"
    monkeypatch.delenv("LUMEN_MEMORY_HOME", raising=False)
    monkeypatch.setenv("LUMEN_DATA", str(data))
    monkeypatch.setattr(retrieval, "BUNDLED_HOME", bundle, raising=False)
    monkeypatch.setattr(memory_install, "supported", lambda: True)
    assert retrieval.home() == bundle
    ready(legacy)
    assert retrieval.home() == legacy
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "explicit"))
    assert retrieval.home() == tmp_path / "explicit"


def test_unsupported_cpu_keeps_text_fallback_even_with_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    ready(bundle)
    monkeypatch.delenv("LUMEN_MEMORY_HOME", raising=False)
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(retrieval, "BUNDLED_HOME", bundle, raising=False)
    monkeypatch.setattr(memory_install, "supported", lambda: False)
    assert retrieval.home() == tmp_path / "data/memory-search"


def test_setup_does_not_try_to_modify_ready_read_only_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "bundle"
    ready(bundle)
    monkeypatch.setattr(retrieval, "BUNDLED_HOME", bundle, raising=False)
    monkeypatch.setattr(retrieval, "home", lambda: bundle)

    def forbidden(*args, **kwargs):
        raise AssertionError("Bundled runtime must stay immutable")

    monkeypatch.setattr(memory_install, "install", forbidden)
    assert retrieval.search_setup(user={"id": "synthetic", "admin": True}) == {"ready": True}


def test_bundled_worker_keeps_model_lock_on_data_volume(tmp_path):
    import json
    import os
    import subprocess
    import sys

    code = """
import sys,types
from pathlib import Path
from server import memory_local
memory_local.BUNDLED_HOME=Path(sys.argv[1])
class Encoder:
 def __init__(self,*args):pass
class Index:
 def __init__(self,*args):pass
 def advance(self,*args,**kwargs):return 0
 def status(self):return dict(mode='hybrid',ready=0,total=0)
 def scores(self,*args):return {},{}
 def close(self):pass
sys.modules['memory_embedding']=types.SimpleNamespace(Encoder=Encoder)
memory_local.Index=Index
memory_local.worker()
"""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    data = tmp_path / "data"
    result = subprocess.run(
        [sys.executable, "-c", code, str(bundle), str(tmp_path / "index")],
        input=json.dumps(dict(entries=[], query="test")),
        capture_output=True,
        text=True,
        env={**os.environ, "LUMEN_DATA": str(data)},
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert (data / "memory-search/model.lock").is_file()
    assert not (bundle / "model.lock").exists()
