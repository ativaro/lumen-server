"""Encoder administration stays isolated and can be revoked during setup."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import sys
import time

import pytest

from server.db import connection
from server.model_download import download
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_memory_service import daemon as daemon


@pytest.fixture
def support(monkeypatch, tmp_path, request):
    worker = tmp_path / "worker.py"
    worker.write_text("""import json,os,sys,time
from pathlib import Path
assert 'LUMEN_DATABASE_URL' not in os.environ and 'LUMEN_SECRET_KEY' not in os.environ
root=Path(sys.argv[2]); root.mkdir(exist_ok=True)
if sys.argv[1]=='status' and (root/'delay-status').exists():
 (root/'status-started').write_text('yes')
 time.sleep(.4)
if sys.argv[1]=='install':
 (root/'started').write_text('yes')
 if (root/'slow').exists():time.sleep(10)
 (root/'done').write_text('yes')
print(json.dumps(dict(ready=(root/'done').exists(),supported=True,ram_mib=500,model_bytes=127535388)))
""")
    monkeypatch.setenv("LUMEN_MEMORY_SETUP_WORKER", str(worker))
    monkeypatch.setenv("LUMEN_MEMORY_SETUP_PYTHON", sys.executable)
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "model"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    return request.getfixturevalue("rust_server"), tmp_path / "model"


def test_native_encoder_status_and_admin_setup(support):
    native, root = support
    owner, user = account()
    status = native.get("/api/memory/search-status", headers=auth(owner))
    assert status.status_code == 200, status.text
    assert status.json() == dict(
        mode="not_installed",
        ready=0,
        total=0,
        ram_mib=500,
        model_bytes=127535388,
        model_loaded=False,
        can_install=False,
    )
    assert native.post("/api/memory/search-setup", headers=auth(owner)).status_code == 403
    assert not (root / "started").exists()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["can_install"]
    installed = native.post("/api/memory/search-setup", headers=auth(owner))
    assert installed.status_code == 200, installed.text
    assert installed.json() == dict(ready=True)
    assert (root / "done").exists()


def test_encoder_status_requires_its_mobile_area(support):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    native, _ = support
    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ["tasks"])
    assert native.get("/api/memory/search-status", headers=auth(mobile)).status_code == 403
    grants(owner, device, ["tasks", "memory_sync"])
    assert native.get("/api/memory/search-status", headers=auth(mobile)).status_code == 200


def test_setup_stops_when_admin_grant_is_removed(support):
    native, root = support
    owner, user = account()
    root.mkdir(exist_ok=True)
    (root / "slow").write_text("yes")
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(native.post, "/api/memory/search-setup", headers=auth(owner))
        until = time.monotonic() + 4
        while not (root / "started").exists() and time.monotonic() < until:
            time.sleep(0.02)
        assert (root / "started").exists()
        with connection() as db:
            db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
        result = reply.result(timeout=4)
    assert result.status_code == 403, result.text
    assert not (root / "done").exists()


def test_setup_rechecks_admin_after_status_before_launching_install(support):
    native, root = support
    owner, user = account()
    root.mkdir(exist_ok=True)
    (root / "delay-status").write_text("yes")
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(native.post, "/api/memory/search-setup", headers=auth(owner))
        until = time.monotonic() + 4
        while not (root / "status-started").exists() and time.monotonic() < until:
            time.sleep(0.02)
        assert (root / "status-started").exists()
        with connection() as db:
            db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
        result = reply.result(timeout=4)
    assert result.status_code == 403, result.text
    assert not (root / "started").exists()


def test_actual_isolated_support_worker_can_report_without_loading_model(monkeypatch, tmp_path, request):
    monkeypatch.setenv(
        "LUMEN_MEMORY_SETUP_WORKER",
        str(Path(__file__).resolve().parents[1] / "server/memory_support_worker.py"),
    )
    monkeypatch.setenv("LUMEN_MEMORY_SETUP_PYTHON", sys.executable)
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "missing"))
    native = request.getfixturevalue("rust_server")
    owner, _ = account()
    response = native.get("/api/memory/search-status", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "not_installed"


def test_native_status_reports_only_this_accounts_index(daemon, monkeypatch, request):
    import sqlite3

    data, home, _ = daemon
    monkeypatch.setenv("LUMEN_DATA", str(data))
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(home))
    monkeypatch.setenv(
        "LUMEN_MEMORY_SETUP_WORKER",
        str(Path(__file__).resolve().parents[1] / "server/memory_support_worker.py"),
    )
    monkeypatch.setenv("LUMEN_MEMORY_SETUP_PYTHON", sys.executable)
    owner, user = account()
    other, _ = account()
    root = data / "memory-index/accounts" / str(user["id"])
    root.mkdir(parents=True)
    with sqlite3.connect(root / "test.sqlite3") as db:
        db.execute("CREATE TABLE records(complete INT)")
        db.executemany("INSERT INTO records VALUES(?)", [(1,), (1,), (0,), (0,)])
    native = request.getfixturevalue("rust_server")
    state = native.get("/api/memory/search-status", headers=auth(owner)).json()
    assert state["mode"] == "indexing" and state["ready"] == 2 and state["total"] == 4
    state = native.get("/api/memory/search-status", headers=auth(other)).json()
    assert state["mode"] == "ready" and state["total"] == 0
    (root / "status.json").write_text('{"reason":"busy"}')
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["mode"] == "busy"
    (root / "status.json").unlink()
    (root / "test.sqlite3").write_bytes(b"invalid sqlite")
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["mode"] == "unavailable"


def test_actual_support_worker_connects_installer_to_verified_download(monkeypatch, tmp_path):
    import importlib
    from server import memory_support_worker as worker

    installer = importlib.import_module(worker.install.__module__)
    source = tmp_path / "source"
    source.mkdir()
    for name in ("model.onnx", "tokenizer.json"):
        (source / name).write_bytes(b"abc")
    monkeypatch.setattr(installer, "supported", lambda: True)
    monkeypatch.setattr(installer, "BASE", source.as_uri() + "/")
    monkeypatch.setattr(
        installer, "FILES", tuple((name, name, 3) for name in ("model.onnx", "tokenizer.json"))
    )
    monkeypatch.setattr(
        installer,
        "MODEL_FILES",
        {name: hashlib.sha256(b"abc").hexdigest() for name in ("model.onnx", "tokenizer.json")},
    )

    def run(command, **kwargs):
        if command[1:3] == ["-m", "venv"]:
            python = Path(command[-1]) / "bin/python"
            python.parent.mkdir()
            python.touch()

    monkeypatch.setattr(worker.subprocess, "run", run)
    home = tmp_path / "home"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(sys, "argv", ["memory_support_worker", "install", str(home)])
    assert worker.main()["ready"]
    assert (home / "env/bin/python").is_file() and (home / "model/model.onnx").read_bytes() == b"abc"
    assert not list(scratch.iterdir())


def test_model_download_preserves_existing_file_until_hash_and_consent_pass(tmp_path):
    raw = b"new-model"
    source = tmp_path / "source"
    source.write_bytes(raw)
    target = tmp_path / "model"
    target.write_bytes(b"original")
    digest = hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        download(target, source.as_uri(), len(raw), "0" * 64, lambda: None)
    assert target.read_bytes() == b"original"

    def revoked():
        raise PermissionError("revoked")

    with pytest.raises(PermissionError):
        download(target, source.as_uri(), len(raw), digest, revoked)
    assert target.read_bytes() == b"original"
    download(target, source.as_uri(), len(raw), digest, lambda: None)
    assert target.read_bytes() == raw
    assert not list(tmp_path.glob(".download-*"))
