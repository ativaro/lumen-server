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


def test_bundled_resident_keeps_model_lock_on_data_volume(tmp_path):
    import os
    import subprocess
    import sys
    import time
    from server.memory_service import status

    code = """
import sys
from pathlib import Path
from server import memory_service
class Encoder:
 def __init__(self,*args):pass
memory_service.Encoder=Encoder
memory_service.run(Path(sys.argv[1]),Path(sys.argv[2]))
"""
    bundle = tmp_path / "bundle"
    bundle.mkdir(mode=0o500)
    data = tmp_path / "data"
    data.mkdir()
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(bundle), str(data)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "LUMEN_DATA": str(data)},
    )
    try:
        deadline = time.monotonic() + 5
        while not status(data).get("loaded") and time.monotonic() < deadline:
            assert process.poll() is None, process.stderr.read().decode()
            time.sleep(0.02)
        assert status(data)["loaded"]
        assert (data / "memory-search/model.lock").is_file()
        assert not (bundle / "model.lock").exists()
    finally:
        process.terminate()
        process.communicate(timeout=5)
