"""Real local encoder across server consumers; no external LLM or personal account."""

import json
import os
from pathlib import Path
import time
from uuid import uuid4

import pytest

from rust_tool_fixture import document_invoke

from server import assistant_tools, memory_service, native_tools
from server.db import connection
from server.memory_retrieval import notes
from test_assistant_tools import task_for
from test_auth import account
from test_native_tools import running, rpc
from test_project_sync import paired


def test_all_server_ai_search_routes_reuse_model_and_recheck_rights(isolated_database, tmp_path, monkeypatch):
    model, runtime = os.getenv("LUMEN_TEST_MEMORY_MODEL"), os.getenv("LUMEN_TEST_MEMORY_ENV")
    if not model or not runtime:
        pytest.skip("Separate pinned model/runtime required")
    home = tmp_path / "model-home"
    home.mkdir()
    (home / "env").symlink_to(Path(runtime).resolve(), target_is_directory=True)
    (home / "model").symlink_to(Path(model).resolve(), target_is_directory=True)
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(home))
    with memory_service.resident(home):
        deadline = time.monotonic() + 5
        while not memory_service.status().get("loaded") and time.monotonic() < deadline:
            time.sleep(0.02)
        initial = memory_service.status()
        assert initial["loaded"] and initial["requests"] == 0
        owner, user = account()
        stranger, _ = account()
        body = dict(kind="note", title="Antwortlänge", body="Ich bevorzuge kurze Antworten.", ai_allowed=True)
        note = owner.post("/api/documents", json=body).json()
        foreign = stranger.post("/api/documents", json=body).json()
        memory = owner.post("/api/documents", json=dict(body, kind="memory", confirmed=True)).json()
        query = "I like concise answers."

        def check(value):
            raw = json.dumps(value, default=str)
            assert note["id"] in raw and foreign["id"] not in raw

        # The legacy worker imports these same RLS-bound adapters.
        with connection(user["id"]) as db:
            check(notes(db, query))
        task = task_for(user)
        check(document_invoke(task, "lumen_notes_search", dict(query=query), uuid4()))
        with native_tools.binding(running(owner, user), lambda: None) as native:
            check(
                rpc(native, "tools/call", dict(name="lumen_notes_search", arguments=dict(query=query))).json()
            )

        desktop, device = paired(owner, ["desktop", "notes", "memory", "tasks"])
        result = desktop.get("/bridge/knowledge-context", params=dict(q=query))
        result.raise_for_status()
        check(result.json())
        from server import mcp
        from server.devices import token_user

        marker = mcp.caller.set(token_user(device["token"]))
        try:
            check(mcp.lumen_server_read("lumen_notes_search", dict(query=query)))
        finally:
            mcp.caller.reset(marker)
        values = assistant_tools.invoke(task, "lumen_memory_list", dict(query=query), uuid4())
        assert memory["id"] in json.dumps(values, default=str)

        from test_mobile_login import phone

        mobile = phone()
        login = mobile.post(
            "/api/auth/mobile/password",
            json=dict(email=user["email"], password="a sufficiently long test phrase"),
        )
        login.raise_for_status()
        mobile.headers["X-Lumen-CSRF"] = login.json()["csrf"]
        mobile_task = running(mobile, user)
        with native_tools.binding(mobile_task, lambda: None) as native:
            check(
                rpc(native, "tools/call", dict(name="lumen_notes_search", arguments=dict(query=query))).json()
            )
        current = memory_service.status()
        assert current["pid"] == initial["pid"] and current["model_loads"] == 1 and current["requests"] == 7
        assert owner.get("/api/memory/search-status").json()["model_loaded"] is True

        denied = owner.patch(
            "/api/documents/" + note["id"],
            json=dict(title=note["title"], body=note["body"], revision=note["revision"], ai_allowed=False),
        )
        denied.raise_for_status()
        assert document_invoke(task, "lumen_notes_search", dict(query=query), uuid4()) == []
        assert desktop.get("/bridge/knowledge-context", params=dict(q=query)).json() == []
        assert memory_service.status()["pid"] == initial["pid"]
