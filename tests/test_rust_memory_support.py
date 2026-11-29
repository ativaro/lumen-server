"""Encoder status is native; the search bundle comes with the image, not from a setup route."""

import json
import os
import socket
import struct
import threading

import pytest

from memory_cache_fixture import BUNDLE_FILES
from database import connection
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


def test_native_encoder_status_and_no_setup_route(support):
    """The bundle ships with the image; the server offers no second installation path."""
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
    )
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert native.post("/api/memory/search-setup", headers=auth(owner)).status_code in (404, 405)
    assert not root.exists()
    # An installed bundle is reported without downloading or loading anything in the API.
    bundle(root)
    state = native.get("/api/memory/search-status", headers=auth(owner)).json()
    assert state["mode"] == "unavailable" and state["model_loaded"] is False and "can_install" not in state


def test_encoder_status_requires_its_mobile_area(support):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    native, _ = support
    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ["tasks"])
    assert native.get("/api/memory/search-status", headers=auth(mobile)).status_code == 403
    grants(owner, device, ["tasks", "memory_sync"])
    assert native.get("/api/memory/search-status", headers=auth(mobile)).status_code == 200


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
