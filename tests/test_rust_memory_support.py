"""Encoder status and administration are native; setup can be revoked while it runs."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import socket
import struct
import threading
import time

import pytest

from memory_cache_fixture import BUNDLE_FILES
from server.db import connection
from server.model_download import download
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def support(monkeypatch, tmp_path, request):
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "model"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    return request.getfixturevalue("rust_server"), tmp_path / "model"


def bundle(root):
    for name in BUNDLE_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"synthetic-status-only")


@pytest.fixture
def resident(tmp_path):
    """The worker's private status socket, without a model."""
    root = tmp_path / "data/memory-search"
    root.mkdir(parents=True, mode=0o700)
    server = socket.socket(socket.AF_UNIX)
    descriptor = os.open(root, os.O_DIRECTORY)
    server.bind(f"/proc/self/fd/{descriptor}/model.sock")
    os.close(descriptor)
    server.listen(4)
    server.settimeout(0.1)
    stopped = threading.Event()

    def serve():
        while not stopped.is_set():
            try:
                client, _ = server.accept()
            except socket.timeout:
                continue
            with client:
                size = struct.unpack("!I", client.recv(4))[0]
                assert json.loads(client.recv(size))["op"] == "status"
                answer = json.dumps(dict(loaded=True)).encode()
                client.sendall(struct.pack("!I", len(answer)) + answer)

    thread = threading.Thread(target=serve)
    thread.start()
    yield tmp_path / "data"
    stopped.set()
    thread.join(3)
    server.close()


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
    assert not root.exists()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    avx2 = "avx2" in open("/proc/cpuinfo").read().split()
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["can_install"] is avx2
    # An installed bundle is reported without downloading or loading anything in the API.
    bundle(root)
    installed = native.post("/api/memory/search-setup", headers=auth(owner))
    assert installed.status_code == 200, installed.text
    assert installed.json() == dict(ready=True)
    state = native.get("/api/memory/search-status", headers=auth(owner)).json()
    assert state["mode"] == "unavailable" and state["model_loaded"] is False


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
    """Downloads the pinned bundle from its real sources; run with LUMEN_TEST_MEMORY_DOWNLOAD=1."""
    if os.getenv("LUMEN_TEST_MEMORY_DOWNLOAD") != "1":
        pytest.skip("Network download of the pinned search bundle not requested")
    native, root = support
    owner, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(native.post, "/api/memory/search-setup", headers=auth(owner), timeout=30)
        until = time.monotonic() + 4
        while not list(root.glob(".setup-*")) and time.monotonic() < until:
            time.sleep(0.01)
        assert list(root.glob(".setup-*"))
        with connection() as db:
            db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
        result = reply.result(timeout=10)
    assert result.status_code == 403, result.text
    assert not (root / "model/model.onnx").exists()
    assert not list(root.glob(".setup-*"))
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["mode"] == "not_installed"


def test_native_status_reports_only_this_accounts_index(resident, monkeypatch, tmp_path, request):
    import sqlite3

    data = resident
    home = tmp_path / "model"
    bundle(home)
    monkeypatch.setenv("LUMEN_DATA", str(data))
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(home))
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
    assert state["model_loaded"] is True
    state = native.get("/api/memory/search-status", headers=auth(other)).json()
    assert state["mode"] == "ready" and state["total"] == 0
    (root / "status.json").write_text('{"reason":"busy"}')
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["mode"] == "busy"
    (root / "status.json").unlink()
    (root / "test.sqlite3").write_bytes(b"invalid sqlite")
    assert native.get("/api/memory/search-status", headers=auth(owner)).json()["mode"] == "unavailable"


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
