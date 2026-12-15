"""The real local encoder in the native worker, across API, tool process and revocation.

Run with LUMEN_TEST_MEMORY_HOME pointing at an installed bundle (`lumen-backend memory-install DIR`).
No external LLM, no personal account.
"""
import json
import os
import socket
import struct
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_worker
from rust_tool_fixture import document_invoke, drive_tools as drive_tools, running
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


pytestmark = pytest.mark.usefixtures("isolated_database")


def exchange(data, request):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(3)
        client.connect(str(data / "memory-search/model.sock"))
        payload = json.dumps(dict(request, expires=time.monotonic() + 3)).encode()
        client.sendall(struct.pack("!I", len(payload)) + payload)
        size = struct.unpack("!I", client.recv(4))[0]
        raw = b""
        while len(raw) < size:
            raw += client.recv(size - len(raw))
        return json.loads(raw)


def test_worker_serves_one_model_to_api_and_tools_and_rechecks_rights(tmp_path, monkeypatch, request, drive_tools):
    home = os.getenv("LUMEN_TEST_MEMORY_HOME")
    if not home:
        pytest.skip("Installed search bundle required")
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("LUMEN_DATA", str(data))
    monkeypatch.setenv("LUMEN_MEMORY_HOME", home)
    native = request.getfixturevalue("rust_server")
    log = (tmp_path / "worker.log").open("w+")
    worker = native_worker.spawn(stderr=log)
    try:
        owner, user = account()
        stranger, _ = account()
        deadline = time.monotonic() + 20
        while not native.get("/api/memory/search-status", headers=auth(owner)).json()["model_loaded"]:
            assert worker.poll() is None and time.monotonic() < deadline, (log.seek(0), log.read())[1]
            time.sleep(0.1)
        initial = exchange(data, dict(op="status"))
        assert initial["loaded"] and initial["pid"] == worker.pid and initial["requests"] == 0
        assert (data / "memory-search").stat().st_mode & 0o777 == 0o700
        body = dict(kind="note", title="Antwortlänge", body="Ich bevorzuge kurze Antworten.", ai_allowed=True)
        note = owner.post("/api/documents", json=body).json()
        foreign = stranger.post("/api/documents", json=body).json()
        memory = owner.post("/api/documents", json=dict(body, kind="memory", confirmed=True)).json()
        query = "I like concise answers."
        task = running(owner, user)
        # One-shot tool process: no text overlap, so the note is found by meaning only.
        found = json.dumps(document_invoke(task, "lumen_notes_search", dict(query=query), uuid4()), default=str)
        assert note["id"] in found and foreign["id"] not in found
        result = native.get("/api/memory/search", params=dict(q=query), headers=auth(owner))
        assert result.status_code == 200, result.text
        assert result.json()["mode"] == "hybrid"
        assert [row["id"] for row in result.json()["items"]] == [memory["id"]]
        state = native.get("/api/memory/search-status", headers=auth(owner)).json()
        assert state["mode"] == "hybrid" and state["ready"] == state["total"] == 2
        current = exchange(data, dict(op="status"))
        assert current["pid"] == worker.pid and current["model_loads"] == 1 and current["requests"] == 2
        # Malformed and foreign requests fail closed without losing the model.
        assert exchange(data, dict(op="unknown"))["reason"] == "unavailable"
        escape = dict(op="search", home=home, boundary="../escape", project="note", query="x", entries=[])
        assert exchange(data, escape)["reason"] == "unavailable"
        denied = owner.patch(
            "/api/documents/" + note["id"],
            json=dict(title=note["title"], body=note["body"], revision=note["revision"], ai_allowed=False),
        )
        denied.raise_for_status()
        # The previous run already read the note. Withdrawing consent ends its tool connection.
        with pytest.raises(HTTPException) as closed:
            document_invoke(task, "lumen_notes_search", dict(query=query), uuid4())
        assert (closed.value.status_code, closed.value.detail) == (503, "Die Werkzeugverbindung ist beendet.")
        fresh = running(owner, user)
        assert document_invoke(fresh, "lumen_notes_search", dict(query=query), uuid4()) == []
        assert exchange(data, dict(op="status"))["pid"] == worker.pid
    finally:
        worker.terminate()
        worker.wait(timeout=30)
    assert not (data / "memory-search/model.sock").exists()
