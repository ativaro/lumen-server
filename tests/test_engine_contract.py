import pytest
import json
from unittest.mock import MagicMock
import httpx
from server.engine import catalogue_models


def test_null_and_malformed_catalogue_never_becomes_a_free_model():
    with pytest.raises(ValueError):
        catalogue_models(None)
    with pytest.raises(ValueError):
        catalogue_models({"providers": None})
    rows = catalogue_models(
        {
            "providers": [
                None,
                {
                    "id": "demo",
                    "models": {
                        "unknown": {"cost": None},
                        "paid": {"cost": {"input": 1, "output": 0}},
                        "free": {"cost": {"input": 0, "output": 0}},
                        "invalid": None,
                    },
                },
            ]
        }
    )
    assert [r["id"] for r in rows if r["free"]] == ["demo/free"]


def test_setup_and_conversation_share_null_safe_message_parser():
    from server.engine import assistant_messages

    with pytest.raises(RuntimeError, match="Nachrichtenliste"):
        list(assistant_messages(None))
    rows = list(
        assistant_messages(
            [
                None,
                {"info": None},
                {"info": {"role": "assistant"}, "parts": None},
                {
                    "info": {"role": "assistant", "time": None},
                    "parts": [None, {"type": "text", "text": None}, {"type": "text", "text": "Hello 世界"}],
                },
            ]
        )
    )
    assert [text for _, text in rows] == ["Hello 世界", ""]


def test_structured_engine_output_keeps_external_tools_denied(monkeypatch):
    from server import engine

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    client_type = httpx.Client
    for task_extra in ({"routine_id": "routine"}, {"_service_protocol": "Test service decision"}):
        for valid in (True, False):
            calls = []

            def handle(request):
                calls.append(request)
                if request.url.path == "/session":
                    permissions = json.loads(request.content)["permission"]
                    assert permissions == [
                        {"permission": "*", "pattern": "*", "action": "deny"},
                        {"permission": "StructuredOutput", "pattern": "*", "action": "allow"},
                    ]
                    return httpx.Response(200, json={"id": "session"})
                if request.url.path.endswith("/abort"):
                    return httpx.Response(200, json=True)
                assert request.method == "POST" and request.url.path == "/session/session/message"
                payload = json.loads(request.content)
                if "_service_protocol" in task_extra:
                    assert payload["agent"] == "lumen-tools"
                    assert "server executes authorized calls separately" in payload["system"]
                    assert "keine schreibenden Werkzeuge" not in payload["system"]
                schema = payload["format"]["schema"]
                assert schema["additionalProperties"] is False
                assert ("action" if "_service_protocol" in task_extra else "findings") in schema["properties"]
                return httpx.Response(
                    200,
                    json={
                        "info": {
                            "role": "assistant",
                            "time": {"completed": 1},
                            "structured": {"summary": "日本語", "findings": []} if valid else None,
                        },
                        "parts": [{"type": "text", "text": "Unvalidated text must never become an action"}],
                    },
                )

            monkeypatch.setattr(
                engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
            )
            task = dict(
                id="test",
                actor_id="user",
                workspace_id="workspace",
                title="Test",
                prompt="Check",
                **task_extra,
            )
            if valid:
                assert json.loads(engine.respond(task, "", lambda: None))["summary"] == "日本語"
            else:
                with pytest.raises(RuntimeError, match="strukturiertes Ergebnis"):
                    engine.respond(task, "", lambda: None)
            assert calls[-1].url.path.endswith("/abort")


def test_pending_structured_answer_remains_cancellable(monkeypatch):
    from threading import Event
    from server import engine

    started, aborted = Event(), Event()
    client_type = httpx.Client

    def handle(request):
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "session"})
        if request.url.path.endswith("/abort"):
            aborted.set()
            return httpx.Response(200, json=True)
        started.set()
        assert aborted.wait(5), "Cancellation must reach the engine while its prompt is pending"
        return httpx.Response(200, json={})

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
    )

    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        if checks == 1:
            return  # Consent is still valid before submission.
        assert started.wait(5)
        raise RuntimeError("Permission revoked")

    with pytest.raises(RuntimeError, match="Permission revoked"):
        engine.respond(
            dict(
                id="test",
                actor_id="user",
                workspace_id="workspace",
                title="Test",
                prompt="Check",
                routine_id="routine",
            ),
            "",
            cancelled,
        )
    assert aborted.is_set()


def test_revocation_during_session_setup_never_submits_source_text(monkeypatch):
    from server import engine

    client_type = httpx.Client
    calls = []

    def handle(request):
        calls.append(request.url.path)
        assert request.url.path == "/session"
        return httpx.Response(200, json={"id": "session"})

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
    )

    def revoked():
        assert calls == ["/session"]
        raise RuntimeError("Source revoked during setup")

    for extra in ({}, {"routine_id": "routine", "watch_snapshot": {"notes": []}}):
        calls.clear()
        with pytest.raises(RuntimeError, match="Source revoked"):
            engine.respond(
                dict(
                    id="task", actor_id="user", workspace_id="space", title="Check", prompt="Check", **extra
                ),
                "Revoked private source text",
                revoked,
            )
        assert calls == ["/session"]


def test_project_automation_keeps_full_text_and_denies_tools(monkeypatch):
    from server import engine

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    client_type = httpx.Client

    def handle(request):
        if request.url.path == "/session":
            assert json.loads(request.content)["permission"] == [
                {"permission": "*", "pattern": "*", "action": "deny"}
            ]
            return httpx.Response(200, json={"id": "project-session"})
        if request.url.path.endswith("/prompt_async"):
            payload = json.loads(request.content)
            assert "format" not in payload and "sources" in payload["parts"][0]["text"]
            return httpx.Response(204)
        if request.url.path.endswith("/abort"):
            return httpx.Response(200, json=True)
        assert request.method == "GET" and request.url.path.endswith("/message")
        return httpx.Response(
            200,
            json=[
                {
                    "info": {"role": "assistant", "time": {"completed": 1}},
                    "parts": [{"type": "text", "text": "# Full project report"}],
                }
            ],
        )

    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
    )
    task = dict(
        id="test",
        actor_id="user",
        workspace_id="space",
        title="Automation",
        prompt="Report",
        routine_id="routine",
        project_run=True,
    )
    assert engine.respond(task, "sources", lambda: None) == "# Full project report"


def test_native_learning_scopes_tools_preserves_chat_and_deletes_ephemeral_session(monkeypatch):
    from server import engine
    monkeypatch.setattr(engine,'engine',lambda *args,**kwargs:('http://engine','synthetic'))
    monkeypatch.setattr(engine,'load_config',lambda *args:{'model':'test/model'})
    db=MagicMock();monkeypatch.setattr(engine,'connection',db)
    calls=[];client_type=httpx.Client
    def handle(request):
        calls.append(request)
        if request.url.path=='/mcp':return httpx.Response(200,json={'lumen':{'status':'connected'}})
        if request.url.path=='/skill':return httpx.Response(200,json=[{'name':'lumen-memory-learning'}])
        if request.url.path=='/session/status':return httpx.Response(200,json={})
        if request.url.path=='/session':
            assert json.loads(request.content)['permission']==[{'permission':'*','pattern':'*','action':'deny'}, {'permission':'skill','pattern':'lumen-memory-learning','action':'allow'}, {'permission':'lumen_*','pattern':'*','action':'allow'}]
            return httpx.Response(200,json={'id':'learning'})
        if request.url.path.endswith('/prompt_async'):
            body=json.loads(request.content)
            from server.memory_agent import PROMPT
            assert body['agent']=='lumen-native' and body['system']==PROMPT
            assert 'format' not in body
            return httpx.Response(200,json=True)
        if request.method=='GET':return httpx.Response(200,json=[{'info':{'role':'assistant','finish':'stop','time':{'completed':1}},'parts':[{'type':'text','text':'{"memories":[]}'}]}])
        return httpx.Response(200,json=True)
    monkeypatch.setattr(engine.httpx,'Client',lambda **kw:client_type(transport=httpx.MockTransport(handle),**kw))
    result=engine.respond(dict(id='task',actor_id='user',workspace_id='workspace',generation=1,title='Learn',prompt='Synthetic extraction',_memory_learning=True,_native={'learning':True}),'',lambda:None)
    assert result=='{"memories":[]}'
    assert any(r.method=='DELETE' and r.url.path=='/session/learning' for r in calls)
    assert not any('UPDATE tasks SET engine_session' in str(call) for call in db.mock_calls)


def test_ephemeral_setup_uses_persona_but_deletes_session(monkeypatch):
    from server import engine
    from server import persona
    from server.storage_assistant import Decision

    monkeypatch.setattr(engine, "engine", lambda *a: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *a: {"model": "test/model"})
    db = MagicMock()
    monkeypatch.setattr(engine, "connection", db)
    monkeypatch.setattr(persona, "load", lambda *a: persona.DEFAULT)
    calls = []
    client_type = httpx.Client
    def handle(request):
        calls.append(request)
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "setup-session"})
        if request.url.path.endswith("/message"):
            payload = json.loads(request.content)
            assert payload["format"]["schema"] == Decision.model_json_schema()
            return httpx.Response(200, json={"info": {"role": "assistant", "time": {"completed": 1}, "structured": {"action": "answer", "text": "Welche NAS?"}}, "parts": []})
        return httpx.Response(200, json=True)
    monkeypatch.setattr(engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw))
    result = engine.respond(dict(id="unused",actor_id="test",workspace_id="private",title="Setup",prompt="Help",_ephemeral=True,_service_protocol="Storage only",_service_schema=Decision.model_json_schema()), "", lambda: None)
    assert json.loads(result)["text"] == "Welche NAS?"
    db.return_value.__enter__.return_value.execute.assert_not_called()
    assert calls[-1].method == "DELETE" and calls[-1].url.path == "/session/setup-session"
