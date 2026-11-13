from engine_transport_fixture import engine_wire as engine_wire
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
    async_client_type = httpx.AsyncClient
    pure_schema = {"type": "object", "additionalProperties": False, "properties": {"findings": {"type": "array"}}}
    for task_extra in ({"routine_id": "routine"}, {"_service_protocol": "Test service decision"},
                       {"_structured_schema": pure_schema}):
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
                if '_structured_schema' in task_extra:
                    assert 'agent' not in payload and payload['format']['schema'] == pure_schema
                    assert 'keine schreibenden Werkzeuge' in payload['system']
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
            monkeypatch.setattr(
                engine.httpx, "AsyncClient", lambda **kw: async_client_type(transport=httpx.MockTransport(handle), **kw)
            )
            task = dict(
                id="test",
                actor_id="user",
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
    import asyncio
    from threading import Event
    from server import engine

    started, aborted, request_cancelled = Event(), Event(), Event()
    client_type = httpx.Client
    async_client_type = httpx.AsyncClient

    def handle(request):
        if request.url.path.endswith("/abort"):
            aborted.set()
            return httpx.Response(200, json=True)
        assert request.url.path == "/session"
        return httpx.Response(200, json={"id": "session"})

    async def handle_async(request):
        if request.url.path.endswith("/abort"):
            aborted.set()
            return httpx.Response(200, json=True)
        started.set()
        try:
            await asyncio.Future()  # Abort deliberately does not release this independent request.
        finally:
            request_cancelled.set()

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
    )
    monkeypatch.setattr(
        engine.httpx, "AsyncClient", lambda **kw: async_client_type(transport=httpx.MockTransport(handle_async), **kw)
    )

    def cancelled():
        if started.is_set():
            raise RuntimeError("Permission revoked")

    with pytest.raises(RuntimeError, match="Permission revoked"):
        engine.respond(
            dict(
                id="test",
                actor_id="user",
                title="Test",
                prompt="Check",
                routine_id="routine",
            ),
            "",
            cancelled,
        )
    assert aborted.is_set()
    assert request_cancelled.is_set()


def test_structured_cancellation_closes_real_http_socket_without_releasing_response(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread
    import time
    from server import engine

    started, disconnected = Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path.endswith("/message"):
                started.set()
                self.connection.settimeout(5)
                if self.connection.recv(1) == b"":
                    disconnected.set()
                return
            body = json.dumps({"id": "session"} if self.path == "/session" else True).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, name="synthetic-engine-http")
    thread.start()
    monkeypatch.setattr(engine, "engine", lambda *a: (f"http://127.0.0.1:{server.server_port}", "synthetic"))
    monkeypatch.setattr(engine, "load_config", lambda *a: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())

    def cancelled():
        if started.is_set():
            raise RuntimeError("Permission revoked")

    try:
        before = time.monotonic()
        with pytest.raises(RuntimeError, match="Permission revoked"):
            engine.respond(dict(id="test", actor_id="user", title="Synthetic", prompt="Synthetic",
                                _service_protocol="Synthetic decision"), "", cancelled)
        assert time.monotonic() - before < 4
        assert disconnected.wait(2), "The cancelled request must close its actual HTTP socket"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
    assert not thread.is_alive()


def test_revocation_during_session_setup_never_submits_source_text(monkeypatch):
    from server import engine

    client_type = httpx.Client
    calls = []

    def handle(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/abort"):
            return httpx.Response(200, json=True)
        assert request.url.path == "/session"
        return httpx.Response(200, json={"id": "session"})

    monkeypatch.setattr(engine, "engine", lambda *args: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw)
    )

    def revoked():
        if calls:
            raise RuntimeError("Source revoked during setup")

    for extra in ({}, {"routine_id": "routine", "watch_snapshot": {"notes": []}}):
        calls.clear()
        with pytest.raises(RuntimeError, match="Source revoked"):
            engine.respond(
                dict(
                    id="task", actor_id="user", title="Check", prompt="Check", **extra
                ),
                "Revoked private source text",
                revoked,
            )
        assert calls == ["/session", "/session/session/abort"]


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
    result=engine.respond(dict(id='task',actor_id='user',generation=1,title='Learn',prompt='Synthetic extraction',_memory_learning=True,_native={'learning':True}),'',lambda:None)
    assert result=='{"memories":[]}'
    assert any(r.method=='DELETE' and r.url.path=='/session/learning' for r in calls)
    assert not any('UPDATE tasks SET engine_session' in str(call) for call in db.mock_calls)


def test_ephemeral_setup_uses_persona_but_deletes_session(monkeypatch):
    from server import engine
    from server import persona
    schema = {"type": "object", "properties": {"action": {"type": "string"}, "text": {"type": "string"}}, "required": ["action"]}

    monkeypatch.setattr(engine, "engine", lambda *a: ("http://engine", "test"))
    monkeypatch.setattr(engine, "load_config", lambda *a: {"model": "test/model"})
    db = MagicMock()
    monkeypatch.setattr(engine, "connection", db)
    monkeypatch.setattr(persona, "load", lambda *a: persona.DEFAULT)
    calls = []
    client_type = httpx.Client
    async_client_type = httpx.AsyncClient
    def handle(request):
        calls.append(request)
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "setup-session"})
        if request.url.path.endswith("/message"):
            payload = json.loads(request.content)
            assert payload["format"]["schema"] == schema
            return httpx.Response(200, json={"info": {"role": "assistant", "time": {"completed": 1}, "structured": {"action": "answer", "text": "Welche NAS?"}}, "parts": []})
        return httpx.Response(200, json=True)
    monkeypatch.setattr(engine.httpx, "Client", lambda **kw: client_type(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(engine.httpx, "AsyncClient", lambda **kw: async_client_type(transport=httpx.MockTransport(handle), **kw))
    result = engine.respond(dict(id="unused",actor_id="test",title="Setup",prompt="Help",_ephemeral=True,_service_protocol="Storage only",_service_schema=schema), "", lambda: None)
    assert json.loads(result)["text"] == "Welche NAS?"
    db.return_value.__enter__.return_value.execute.assert_not_called()
    assert calls[-1].method == "DELETE" and calls[-1].url.path == "/session/setup-session"


@pytest.mark.parametrize('valid', [True, False])
@pytest.mark.parametrize('finish', ['stop', 'tool-calls'])
def test_native_routine_preserves_structured_findings_after_service_tools(monkeypatch, valid, finish):
    from server import engine
    from server.findings import Evaluation
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: ('http://engine', 'synthetic'))
    monkeypatch.setattr(engine, 'load_config', lambda *args: {'model': 'test/model'})
    monkeypatch.setattr(engine, 'connection', MagicMock())
    monkeypatch.setattr(engine, 'record_native_trace', lambda *args: None)
    monkeypatch.setattr(engine.time, 'sleep', lambda _: None)
    sync, asynchronous = httpx.Client, httpx.AsyncClient
    def handle(request):
        path = request.url.path
        if path == '/mcp':return httpx.Response(200, json={'lumen': {'status': 'connected'}, 'm_aaaaaaaaaaaa': {'status': 'connected'}})
        if path == '/skill':return httpx.Response(200, json=[{'name': n} for n in engine.NATIVE_SKILLS])
        if path == '/session':
            assert {'permission': 'StructuredOutput', 'pattern': '*', 'action': 'allow'} in json.loads(request.content)['permission']
            return httpx.Response(200, json={'id': 'routine'})
        if path in ('/session/status', '/session/routine/abort'):return httpx.Response(200, json={})
        assert request.method == 'POST' and path == '/session/routine/message'
        payload = json.loads(request.content)
        assert payload['format']['schema'] == Evaluation.model_json_schema()
        assert payload['agent'] == 'lumen-native' and 'explicitly delegated' in payload['system']
        return httpx.Response(200, json={'info': {'role': 'assistant', 'finish': finish, 'time': {'completed': 1},
            'structured': {'summary': 'Service checked', 'findings': []} if valid else None},
            'parts': [{'type': 'text', 'text': 'Ordinary text is not the validated result'}]})
    monkeypatch.setattr(engine.httpx, 'Client', lambda **kw: sync(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(engine.httpx, 'AsyncClient', lambda **kw: asynchronous(transport=httpx.MockTransport(handle), **kw))
    task = dict(id='task', actor_id='user', title='Routine', prompt='Check service', routine_id='routine',
                _native={'remote_mcp': {'m_aaaaaaaaaaaa': {}}})
    if valid:
        assert Evaluation.model_validate_json(engine.respond(task, '', lambda: None)).summary == 'Service checked'
    else:
        with pytest.raises(RuntimeError, match='strukturiertes Ergebnis'):engine.respond(task, '', lambda: None)


@pytest.mark.parametrize('name,status,expected', [
    ('StructuredOutputError', None, 'kein gültiges strukturiertes Ergebnis'),
    ('ProviderAuthError', 401, 'HTTP 401'),
    ('APIError', 429, 'HTTP 429'),
    ('SECRET_SENTINEL', None, 'ProviderError'),
])
def test_provider_error_is_safe_and_format_failure_does_not_blame_credentials(monkeypatch, name, status, expected):
    from server import engine
    monkeypatch.setattr(engine, 'engine', lambda *args: ('http://engine', 'synthetic'))
    monkeypatch.setattr(engine, 'load_config', lambda *args: {'model': 'fixture/model'})
    monkeypatch.setattr(engine, 'connection', MagicMock())
    client_type, async_type = httpx.Client, httpx.AsyncClient
    def reply(request):
        if request.url.path == '/session':
            return httpx.Response(200, json={'id': 'fixture-session'})
        if request.url.path.endswith('/abort'):
            return httpx.Response(200, json=True)
        return httpx.Response(200, json={'info': {'role': 'assistant', 'error': {
            'name': name, 'data': {'statusCode': status, 'message': 'SECRET_SENTINEL'},
        }}, 'parts': []})
    monkeypatch.setattr(engine.httpx, 'Client', lambda **kw: client_type(transport=httpx.MockTransport(reply), **kw))
    monkeypatch.setattr(engine.httpx, 'AsyncClient', lambda **kw: async_type(transport=httpx.MockTransport(reply), **kw))
    with pytest.raises(RuntimeError) as error:
        engine.respond(dict(id='fixture-task', actor_id='fixture-user', title='Test', prompt='Check', routine_id='fixture'), '', lambda: None)
    assert expected in str(error.value)
    assert 'SECRET_SENTINEL' not in str(error.value)
    if name == 'StructuredOutputError':
        assert 'Kontingent' not in str(error.value) and 'Anbindung' not in str(error.value)
