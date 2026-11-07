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


def test_packaged_model_routes_as_runtime_user(isolated_database, tmp_path):
    """Run the same model contract with the image's UID and its unchanged private model files."""
    import re
    import subprocess
    import sys
    image = os.getenv('LUMEN_MODEL_TEST_IMAGE')
    if not image:
        pytest.skip('Explicit pinned model image required')
    assert re.fullmatch(r'git\.example.com/lumen/server-api@sha256:[a-f0-9]{64}', image)
    from test_rust_access import rust_test_database_url
    settings = {key: os.environ[key] for key in ('LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN')}
    settings.update(LUMEN_DATABASE_URL=rust_test_database_url(), LUMEN_ORIGIN='http://testserver',
                    LUMEN_COOKIE_SECURE='false', LUMEN_TEST_MEMORY_MODEL='/opt/lumen-memory/model',
                    LUMEN_TEST_MEMORY_ENV='/opt/lumen-memory/env')
    environment = tmp_path/'runtime.env'
    environment.write_text('\n'.join(key+'='+value for key,value in settings.items())+'\n')
    environment.chmod(0o600)
    tests = Path(__file__).parent
    dependencies = Path(sys.prefix)/'lib/python3.14/site-packages'
    script = '''import os,site,sys,tempfile,json
site.addsitedir('/qa-testdeps');sys.path.insert(0,'/app/tests')
from pathlib import Path
from pytest import MonkeyPatch
from test_memory_service_model import test_all_server_ai_search_routes_reuse_model_and_recheck_rights
assert os.getuid()==10001
with tempfile.TemporaryDirectory() as path, MonkeyPatch.context() as patch:
 test_all_server_ai_search_routes_reuse_model_and_recheck_rights(None,Path(path),patch)
print(json.dumps({'runtime_uid':os.getuid(),'real_model_routes':7,'same_resident_encoder':True,'revocation_checked':True}))
'''
    try:
        result = subprocess.run(['docker','run','--rm','--network','host','--read-only','--user','10001:10001',
            '--cpus=2','--memory=1536m','--memory-swap=1536m','--cap-drop=ALL',
            '--tmpfs','/tmp:rw,nosuid,nodev,uid=10001,gid=10001,mode=1777,size=256m',
            '--env-file',str(environment),'-v',str(tests)+':/app/tests:ro',
            '-v',str(dependencies)+':/qa-testdeps:ro','--entrypoint','python',image,'-c',script],
            capture_output=True,text=True,timeout=90)
        output = result.stdout+result.stderr
        for value in settings.values():
            if len(value)>20:
                output=output.replace(value,'[redacted]')
        assert result.returncode==0,output
        assert '"real_model_routes": 7' in output
        print(output)
    finally:
        environment.unlink(missing_ok=True)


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
