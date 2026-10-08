"""Opt-in proof with a real pinned engine/model, native skill discovery and native MCP."""

import json
import httpx
import os
import shlex
import shutil
from uuid import uuid4
from urllib.parse import urlsplit
import pytest
from test_engine_live import live_engine  # noqa: F401
from test_native_tools import memory
from server import engine, worker
from server.db import connection

pytestmark = pytest.mark.skipif(
    not os.getenv("LUMEN_LIVE_MODEL_ORIGIN"), reason="Explicit isolated live-model fixture required"
)


def test_native_skill_correction_and_fresh_recall(live_engine, monkeypatch, tmp_path):  # noqa: F811
    client, user, _ = live_engine
    if os.getenv("LUMEN_LIVE_PROVIDER_CONFIG"):
        cfg = json.loads(os.environ["LUMEN_LIVE_PROVIDER_CONFIG"])
        origin = urlsplit(cfg["base_url"])
        monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", f"{origin.scheme}://{origin.netloc}")
        engine.store_provider(user["id"], cfg)
    elif os.getenv("LUMEN_LIVE_NATIVE_MODEL"):
        model = os.environ["LUMEN_LIVE_NATIVE_MODEL"]
        assert model.startswith("opencode/")
        engine.store_provider(user["id"], dict(provider="opencode", model=model, api_key="", base_url=""))
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "true")
    # Native skill loading uses the engine's ordinary ripgrep dependency.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    original_engine = engine.engine
    original_trace = engine.record_native_trace
    seen_errors = set()

    def trace(task, messages, model):
        original_trace(task, messages, model)
        for message in messages:
            for part in message.get("parts", []):
                if (
                    part.get("type") == "tool"
                    and part.get("tool") == "skill"
                    and part.get("state", {}).get("status") == "error"
                ):
                    error = part["state"].get("error", "Skill failed")
                    if error not in seen_errors:
                        seen_errors.add(error)
                        print("NATIVE SKILL ERROR", error, flush=True)

    monkeypatch.setattr(engine, "record_native_trace", trace)

    def prepare(user_id, workspace, **kwargs):
        native = kwargs["native"]
        root = tmp_path / "engines" / str(user_id) / str(workspace) / "native" / native["id"]
        root.mkdir(parents=True)
        shutil.copy2(os.environ["LUMEN_LIVE_ENGINE_BIN"], root / "engine-real")
        shutil.copy2(os.environ["LUMEN_LIVE_MODEL_CA"], root / "ca.pem")
        wrapper = root / "engine"
        wrapper.write_text(
            "#!/bin/sh\nexport NODE_EXTRA_CA_CERTS="
            + shlex.quote(str(root / "ca.pem"))
            + "\nexec "
            + shlex.quote(str(root / "engine-real"))
            + ' "$@"\n'
        )
        wrapper.chmod(0o700)
        monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(wrapper))
        url, password = original_engine(user_id, workspace, **kwargs)
        with httpx.Client(base_url=url, auth=("opencode", password), timeout=30) as client:
            response = client.get("/skill")
            response.raise_for_status()
            assert "lumen-memory" in {s["name"] for s in response.json()}
        return url, password

    monkeypatch.setattr(engine, "engine", prepare)
    old = memory(client, user)
    assert client.put('/api/memory/preferences', json=dict(enabled=True, learn=False,
        solutions=True, automatic=False, revision=0)).status_code == 200
    old = client.patch(
        "/api/documents/" + old["id"],
        json={**old, "title": "Reisepräferenz", "body": "Ich bevorzuge den Bus."},
    ).json()

    def ask(prompt, listing=True):
        created = client.post(
            "/api/tasks",
            json=dict(workspace_id=str(user["workspace_id"]), prompt=prompt, idempotency_key=str(uuid4())),
        ).json()
        worker.execute(created["id"])
        result = client.get("/api/tasks/" + created["id"]).json()
        with connection() as db:
            trace = db.execute("SELECT engine_trace FROM tasks WHERE id=%s", (created["id"],)).fetchone()[
                "engine_trace"
            ]
        print("NATIVE TRACE", json.dumps(trace), flush=True)
        assert result["state"] == "completed", result.get("error")
        assert trace and "lumen-memory" in trace["skills"]
        if listing:
            assert any(
                t["name"] == "lumen_lumen_memory_list" and t["state"] == "completed" for t in trace["tools"]
            )
        return result, trace

    changed, trace = ask(
        "Bitte korrigiere meine gespeicherte Reisepräferenz: Ich bevorzuge jetzt den Zug. Die bestehende Erinnerung soll ersetzt werden. Bereite die Vorschau vor."
    )
    proposals = client.get("/api/tasks/" + changed["id"] + "/proposals").json()
    assert len(proposals) == 1 and proposals[0]["document_id"] == old["id"]
    assert proposals[0]["state"] == "pending"
    assert client.get("/api/documents/" + old["id"]).json()["body"] == old["body"]
    assert any(
        t["name"] == "lumen_lumen_memory_propose" and t["state"] == "completed" for t in trace["tools"]
    )
    approved = client.post("/api/proposals/" + proposals[0]["id"] + "/approve")
    assert approved.status_code == 200 and approved.json()["id"] == old["id"]
    recalled, _ = ask(
        "Welches Verkehrsmittel bevorzuge ich laut meinen gespeicherten Erinnerungen? Nenne nur die aktuelle Präferenz."
    )
    assert "zug" in recalled["result"].lower() or "train" in recalled["result"].lower()
    assert "bus" not in recalled["result"].lower()
    rows = client.get(
        "/api/documents", params=dict(workspace=str(user["workspace_id"]), kind="memory")
    ).json()
    assert len(rows) == 1 and rows[0]["id"] == old["id"]
    _, trace = ask('Bitte öffne die vollständige Erinnerung mit der ID '+old['id']+
                   ' über das Lesewerkzeug und gib ihren aktuellen Inhalt wieder.', listing=False)
    assert any(t['name']=='lumen_lumen_memory_read' and t['state']=='completed' for t in trace['tools'])
    forgotten, trace = ask('Bitte vergiss meine gespeicherte Reisepräferenz vollständig. Bereite dafür die Löschvorschau vor.')
    assert any(t['name']=='lumen_lumen_memory_forget' and t['state']=='completed' for t in trace['tools'])
    proposals = client.get('/api/tasks/'+forgotten['id']+'/proposals').json()
    assert len(proposals)==1 and proposals[0]['operation']=='forget' and proposals[0]['document_id']==old['id']
    assert client.get('/api/documents/'+old['id']).status_code==200
    assert client.post('/api/proposals/'+proposals[0]['id']+'/approve').status_code==200
    assert client.get('/api/documents/'+old['id']).status_code==404
    recalled, _ = ask('Welche Reisepräferenz steht aktuell in meinem Gedächtnis? Suche danach. Erfinde keine Präferenz.')
    assert not client.get('/api/documents',params=dict(workspace=str(user['workspace_id']),kind='memory')).json()
    assert not engine._processes
    assert not list(tmp_path.glob("engines/*/*/native/*"))
    print(
        "PASS: real native skill -> search/read/correct/forget -> exact preview approvals -> fresh sessions; forgotten memory absent."
    )
