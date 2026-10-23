import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from server import memory_service as service
from server.memory_core import Entry
from server.memory_local import invalidate


@pytest.fixture
def daemon(request):
    with tempfile.TemporaryDirectory(prefix="lm-") as directory:
        data = Path(directory)
        if getattr(request, "param", False):
            data.chmod(0o2700)
        home = data / "bundle"
        for name in ("env/bin/python", "model/model.onnx", "model/tokenizer.json"):
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        code = """
import sys
from array import array
from pathlib import Path
from server import memory_service as s
class Encoder:
 def __init__(self, path):
  with (Path(sys.argv[2])/'loads').open('a') as f:f.write('load\\n')
 def encode(self, text, start=0):yield array('f',[1.0]+[0.0]*383)
 def excerpt(self,text,position):return text
class Index(s.Index):
 def scores(self,entries,query,encoder):
  found={}
  for e in entries:
   row=self.db.execute('SELECT revision,digest,complete FROM records WHERE id=?',(e.id,)).fetchone()
   if row and row==(str(e.revision),self.digest(e),1):found[(e.id,e.revision)]=.8
  return found,{k:0 for k in found}
s.Encoder=Encoder;s.Index=Index
s.run(Path(sys.argv[1]),Path(sys.argv[2]))
"""
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(home), str(data)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        try:
            deadline = time.monotonic() + 5
            while not service.status(data).get("loaded") and time.monotonic() < deadline:
                assert process.poll() is None, process.stderr.read().decode()
                time.sleep(0.02)
            assert service.status(data)["loaded"]
            yield data, home, process
        finally:
            process.terminate()
            process.communicate(timeout=5)


@pytest.mark.parametrize("daemon", [False, True], indirect=True)
def test_reuses_one_model_for_accounts_and_cannot_restore_revoked_vectors(daemon, monkeypatch):
    data, home, process = daemon
    monkeypatch.setenv("LUMEN_DATA", str(data))
    users = [str(uuid4()), str(uuid4())]
    for user in users:
        row = Entry(str(uuid4()), "Antwortlänge", "Kurze Antworten", "1", user, allowed=True)
        cache = data / "memory-index/accounts" / user
        for _ in range(2):
            result = service.retrieve(
                [row], "concise answers", boundary=user, project="note", home=home, cache=cache
            )
            assert result["scores"] == {(row.id, "1"): 0.8}
        invalidate(cache)
        # A queued snapshot must never prepare the index after revocation.
        request = dict(
            op="search",
            home=str(home),
            boundary=user,
            project="note",
            query="concise answers",
            entries=[row.__dict__],
        )
        assert service.exchange(data, request)["scores"] == []
    state = service.status(data)
    assert state["pid"] == process.pid and state["requests"] == 6
    assert (data / "loads").read_text() == "load\n"
    assert (data / "memory-search/model.lock").exists()
    assert not (home / "model.lock").exists()
    assert (data / "memory-search").stat().st_mode & 0o777 == 0o700


def test_rejects_malformed_and_oversized_requests_without_losing_model(daemon):
    data, home, process = daemon
    for payload in (
        dict(op="unknown"),
        dict(op="search", home=str(home), boundary="../escape", project="note", entries=[]),
    ):
        assert service.exchange(data, payload)["reason"] == "unavailable"
    with service.connect(data) as client:
        client.sendall(struct.pack("!I", service.MAX_INPUT + 1))
        assert json.loads(service.receive(client, time.monotonic() + 1))["reason"] == "unavailable"
    assert service.status(data)["pid"] == process.pid


def test_unavailable_service_returns_text_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    user = str(uuid4())
    row = Entry(str(uuid4()), "Test", "text", "1", user, allowed=True)
    monkeypatch.setattr(service, "availability", lambda _: True)
    result = service.retrieve(
        [row],
        "text",
        boundary=user,
        project="note",
        home=tmp_path / "bundle",
        cache=tmp_path / "memory-index/accounts" / user,
    )
    assert result["mode"] == "text" and result["reason"] == "unavailable"


def test_parallel_accounts_share_process_and_background_index(daemon, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    data, home, process = daemon
    monkeypatch.setenv("LUMEN_DATA", str(data))

    def find(_):
        user = str(uuid4())
        entries = [Entry(str(uuid4()), "Title", "Body", "1", user, allowed=True) for _ in range(64)]
        result = service.retrieve(
            entries,
            "query",
            boundary=user,
            project="memory",
            home=home,
            cache=data / "memory-index/accounts" / user,
        )
        assert result["mode"] == "indexing"
        return user, entries

    with ThreadPoolExecutor(max_workers=4) as pool:
        found = list(pool.map(find, range(4)))
    # The final background snapshot completes without another request/model start.
    deadline = time.monotonic() + 3
    complete = False
    while not complete and time.monotonic() < deadline:
        for user, entries in found:
            index = service.Index(service.cache_path(data, user, "memory"))
            complete = index.status()["ready"] == 64
            index.close()
            if complete:
                break
        time.sleep(0.01)
    assert complete and service.status(data)["pid"] == process.pid
    assert (data / "loads").read_text() == "load\n"


def test_supervisor_restarts_and_only_passes_model_environment(tmp_path, monkeypatch):
    import threading

    created = threading.Event()
    processes = []

    class Process:
        dead = False

        def __init__(self, command, env, **kwargs):
            assert not any("SECRET" in key or "DATABASE" in key for key in env)
            assert env["OPENBLAS_NUM_THREADS"] == "1"
            processes.append(self)
            created.set()

        def poll(self):
            return 1 if self.dead else None

        def terminate(self):
            self.dead = True

        def wait(self, **kwargs):
            return 0

    monkeypatch.setattr(service.subprocess, "Popen", Process)
    monkeypatch.setattr(service, "availability", lambda _: True)
    monkeypatch.setattr(service, "status", lambda _: dict(loaded=False))
    monkeypatch.setenv("LUMEN_DATABASE_URL", "must-not-reach-model")
    monkeypatch.setenv("LUMEN_SECRET_KEY", "must-not-reach-model")
    with service.resident(tmp_path):
        assert created.wait(2)
        processes[0].dead = True
        created.clear()
        assert created.wait(3)
        assert len(processes) == 2
    assert processes[-1].dead


def test_pending_snapshot_expires_before_accept_even_with_queued_status_requests(tmp_path, monkeypatch):
    import socket

    listener = socket.socket(socket.AF_UNIX)
    fake = MagicMock(wraps=listener)
    client = MagicMock()
    client.__enter__.return_value = client
    client.getsockopt.return_value = struct.pack("3i", 1, os.getuid(), os.getgid())
    fake.accept.side_effect = [(client, None), (client, None), RuntimeError("stop fixture")]
    monkeypatch.setattr(service.socket, "socket", lambda *_: fake)
    monkeypatch.setattr(service.signal, "signal", lambda *_: None)
    monkeypatch.setattr(service, "Encoder", lambda *_: object())
    clock = [0]
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    requests = iter([dict(op="search", expires=100), dict(op="status", expires=100)])
    monkeypatch.setattr(service, "receive", lambda *_: json.dumps(next(requests)))

    def search(*_):
        clock[0] = 30
        return dict(mode="indexing"), (tmp_path / "cache", [], 20)

    monkeypatch.setattr(service, "search", search)
    answers = []
    monkeypatch.setattr(service, "send", lambda _, result, deadline: answers.append(result))
    real_open = os.open
    locks = []

    def opened(name, *args, **kwargs):
        fd = real_open(name, *args, **kwargs)
        if name == "model.lock":
            locks.append(fd)
        return fd

    monkeypatch.setattr(service.os, "open", opened)
    try:
        with pytest.raises(RuntimeError, match="stop fixture"):
            service.run(tmp_path / "model", tmp_path)
        assert answers[1]["loaded"] and not answers[1]["background_indexing"]
    finally:
        for fd in locks:
            os.close(fd)


def test_group_readable_ipc_directory_is_rejected_before_loading_model(tmp_path):
    path = tmp_path / "memory-search"
    path.mkdir()
    path.chmod(0o750)
    with pytest.raises(ValueError, match="private and owned"):
        service.run(tmp_path / "model", tmp_path)
