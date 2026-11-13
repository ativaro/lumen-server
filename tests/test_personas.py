from engine_transport_fixture import engine_wire as engine_wire
import json
import hashlib
from uuid import uuid4
import httpx
import pytest
from test_auth import account
from server.db import connection
from server.persona import PRESETS, Profile, instruction


def test_personal_profile_permissions_validation_and_conflicts():
    client, user = account()
    other, stranger = account()
    initial = client.get("/api/persona").json()
    assert [p["id"] for p in initial["presets"]] == list(PRESETS)
    assert initial["profile"] == Profile().model_dump() and initial["revision"] == 0
    profile = {
        **initial["profile"],
        "preset": "companion",
        "name": " Lumi\n ",
        "user_name": "Alex",
        "address": "sie",
    }
    saved = client.put("/api/persona", json={"revision": 0, "profile": profile})
    assert saved.status_code == 200, saved.text
    assert saved.json()["profile"]["name"] == "Lumi"
    assert client.get("/api/persona").json()["profile"]["address"] == "sie"
    assert other.get("/api/persona").json()["profile"]["name"] == "Lumen"
    assert client.put("/api/persona", json={"revision": 0, "profile": profile}).status_code == 409
    for patch in ({"humor": "unknown"}, {"preset": "unknown"}, {"name": "x" * 61}, {"permissions": "all"}):
        assert (
            client.put("/api/persona", json={"revision": 1, "profile": {**profile, **patch}}).status_code
            == 422
        )
    csrf = client.headers.pop("X-Lumen-CSRF")
    assert client.put("/api/persona", json={"revision": 1, "profile": profile}).status_code == 403
    client.headers["X-Lumen-CSRF"] = csrf
    with connection(stranger["id"]) as db:
        assert (
            db.execute("SELECT * FROM persona_preferences WHERE user_id=%s", (user["id"],)).fetchone() is None
        )
        assert (
            db.execute(
                "UPDATE persona_preferences SET profile='{}' WHERE user_id=%s RETURNING user_id",
                (user["id"],),
            ).fetchone()
            is None
        )
    reset = client.put("/api/persona", json={"revision": 1, "profile": {"preset": "professional"}}).json()
    assert reset["profile"]["length"] == "short" and reset["profile"]["name"] == "Lumen"


@pytest.mark.parametrize("preset", ["challenger", "kate"])
def test_conversation_choice_inherits_resets_and_keeps_replay_stable(preset):
    client, user = account()
    body = {
        "prompt": "Synthetic",
        "idempotency_key": str(uuid4()),
        "persona_choice": preset,
    }
    first = client.post("/api/tasks", json=body).json()
    assert first["persona_choice"] == preset
    assert client.post("/api/tasks", json=body).json()["id"] == first["id"]
    assert client.post("/api/tasks", json={**body, "persona_choice": "maker"}).status_code == 409
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Synthetic' WHERE id=%s", (first["id"],))
    follow = {**body, "parent_id": first["id"], "idempotency_key": str(uuid4())}
    follow.pop("persona_choice")
    second = client.post("/api/tasks", json=follow).json()
    assert second["persona_choice"] == preset
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (second["id"],))
    reset = client.post(
        "/api/tasks",
        json={**follow, "parent_id": second["id"], "idempotency_key": str(uuid4()), "persona_choice": ""},
    ).json()
    assert reset["persona_choice"] == ""
    assert (
        client.post(
            "/api/tasks", json={**body, "idempotency_key": str(uuid4()), "persona_choice": "invented"}
        ).status_code
        == 422
    )
    # An omitted choice does not change the normalized request on the current owner model.
    old = {k: v for k, v in body.items() if k != "persona_choice"}
    old["idempotency_key"] = str(uuid4())
    task = client.post("/api/tasks", json=old).json()
    normalized_request = {**old, "data_owner": [str(user["id"]), None], "kind": "assistant", "target": "server", "context_ids": []}
    assert (
        task["request_hash"]
        == hashlib.sha256(json.dumps(normalized_request, sort_keys=True).encode()).hexdigest()
    )
    client.put("/api/persona", json={"revision": 0, "profile": {"preset": "professional"}})
    assert client.post("/api/tasks", json=old).json()["id"] == task["id"]


def test_kate_profile_keeps_identity_overrides_and_style_boundaries():
    client, user = account()
    profile = dict(preset="kate", name="Nova", address="sie", length="detailed", humor="none")
    response = client.put("/api/persona", json={"revision": 0, "profile": profile})
    assert response.status_code == 200, response.text
    saved = client.get("/api/persona").json()["profile"]
    assert all(saved[key] == value for key, value in profile.items())
    from server.persona import KATE_STYLE, load

    with connection(user["id"]) as db:
        assert load(db, user["id"]) == saved
        alternative = load(db, user["id"], "guide")
    assert alternative["name"] == "Nova" and alternative["address"] == "sie"
    assert KATE_STYLE in instruction(saved)
    assert "no new tools, permissions" in instruction(saved)
    assert '"length": "Ausführlich"' in instruction(saved)
    assert '"humor": "Keiner"' in instruction(saved)
    for preset in PRESETS:
        assert (KATE_STYLE in instruction({"preset": preset})) == (preset == "kate")
    assert Profile().preset == "guide"


def test_worker_uses_own_profile_and_selected_preset_without_new_permissions(monkeypatch, tmp_path):
    from server import engine
    import native_worker as task_execution

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    client.put(
        "/api/persona",
        json={
            "revision": 0,
            "profile": {
                "preset": "companion",
                "name": 'Lumi "quoted"',
                "user_name": "Alex",
                "address": "sie",
            },
        },
    )
    monkeypatch.setattr(engine, "engine", lambda *args,**kwargs: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    client_type = httpx.Client
    async_client_type = httpx.AsyncClient
    for preset in PRESETS:

        def handle(request):
            if request.url.path == '/mcp':return httpx.Response(200,json={'lumen':{'status':'connected'}})
            if request.url.path == '/skill':return httpx.Response(200,json=[{'name':name} for name in engine.NATIVE_SKILLS])
            if request.url.path == '/session/status':return httpx.Response(200,json={})
            if request.url.path == "/session":
                permissions = json.loads(request.content)["permission"]
                deny = {"permission": "*", "pattern": "*", "action": "deny"}
                assert permissions == [deny]+[dict(permission='skill',pattern=name,action='allow') for name in engine.NATIVE_SKILLS]+[dict(permission='lumen_*',pattern='*',action='allow')]
                return httpx.Response(200, json={"id": "session"})
            if request.method == "POST" and request.url.path.endswith(("/prompt_async", "/message")):
                payload = json.loads(request.content)
                system = payload["system"]
                assert '"persona": "' + preset + '"' in system
                assert '"display_name": "Lumi \\"quoted\\""' in system
                assert '"user_name": "Alex"' in system and '"address": "Sie"' in system
                assert "no new tools, permissions" in system
                assert "subordinate to the task, output format and tool permissions" in system
                assert ("Kate character:" in system) == (preset == "kate")
                if "format" in payload:
                    assert payload["format"]["type"] == "json_schema"
                    assert '"answer"' in json.dumps(payload["format"]["schema"])
                    return httpx.Response(
                        200,
                        json={
                            "info": {
                                "role": "assistant",
                                "time": {"completed": 1},
                                "structured": {
                                    "action": "answer",
                                    "text": "## Synthetic result\n\nFull report.",
                                },
                            },
                            "parts": [],
                        },
                    )
                return httpx.Response(204)
            if request.url.path.endswith("/abort"):
                return httpx.Response(200, json=True)
            return httpx.Response(
                200,
                json=[
                    {
                        "info": {"role": "assistant", "time": {"completed": 1}, "finish":"stop"},
                        "parts": [{"type": "text", "text": "## Synthetic result\n\nFull report."}],
                    }
                ],
            )

        monkeypatch.setattr(
            engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
        )
        monkeypatch.setattr(
            engine.httpx, "AsyncClient", lambda **kw: async_client_type(transport=httpx.MockTransport(handle), **kw)
        )
        task = client.post(
            "/api/tasks",
            json={
                "prompt": "Synthetic style check",
                "idempotency_key": str(uuid4()),
                "persona_choice": preset,
            },
        ).json()
        task_execution.execute(task["id"])
        result = client.get("/api/tasks/" + task["id"]).json()
        assert result["state"] == "completed", result.get("error")
        assert result["result"] == "## Synthetic result\n\nFull report." and result["artifact_id"]
    assert "Gender presentation never implies skills or stereotypes" in instruction(
        Profile(presentation="female").model_dump()
    )
