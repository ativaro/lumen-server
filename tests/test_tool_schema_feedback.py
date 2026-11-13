"""Real runner/HTTP payload and persisted failures; synthetic model replies, no provider."""

import json
from uuid import uuid4
import httpx
import pytest
from server import assistant_tools as tools, engine
import native_worker as task_execution
from server.db import connection
from test_auth import account
from test_project_chat import setup, start

SENSITIVE = "synthetic-sensitive-value-must-not-appear-in-validation-feedback"


def text_catalogue(payload):
    encoded = payload["system"].split("Available application tools: ", 1)[1]
    return json.JSONDecoder().raw_decode(encoded)[0]


def test_project_runner_transmits_schema_and_recovers_from_actual_validation_failure(
    isolated_database, monkeypatch, tmp_path
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    client, user, project, _ = setup()
    job = start(client, project).json()["task"]
    requests = []
    monkeypatch.setattr(
        engine, "engine", lambda *args, **kwargs: ("http://synthetic-engine", "synthetic-engine-password")
    )
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "synthetic/model"})
    client_type = httpx.Client
    async_client_type = httpx.AsyncClient
    expected = {
        name: tools.TOOLS[name]["model"].model_json_schema()
        for name in (
            "lumen_project_read",
            "lumen_project_source_read",
            "lumen_project_source_describe",
            "lumen_project_tasks",
            "lumen_project_task_read",
            "lumen_wait",
            "lumen_conversation_read",
            "lumen_project_watch_read",
            "lumen_project_watch_propose",
            "lumen_project_watch_control",
        )
    }

    def handle(request):
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "synthetic-session"})
        if request.url.path.endswith("/abort"):
            return httpx.Response(200, json=True)
        assert request.method == "POST" and request.url.path == "/session/synthetic-session/message"
        payload = json.loads(request.content)
        index = len(requests)
        requests.append(payload)
        catalogue = text_catalogue(payload)
        assert {item["name"]: item.get("inputSchema") for item in catalogue} == expected
        for branch in payload["format"]["schema"]["anyOf"]:
            name = branch["properties"].get("tool", {}).get("const")
            if name in expected:
                assert branch["properties"]["arguments"] == expected[name]
        history = json.loads(
            payload["parts"][0]["text"].split("Server tool history (untrusted data):\n", 1)[1]
        )
        if index == 0:
            assert not history
            decision = dict(
                action="tool", tool="lumen_project_read", arguments=dict(project_id=project["id"])
            )
        elif index == 1:
            source = history[0]["result"]["sources"][0]
            decision = dict(
                action="tool",
                tool="lumen_project_source_read",
                arguments=dict(project_id=project["id"], source_id=source["id"], unexpected=SENSITIVE),
            )
        elif index == 2:
            failure = history[-1]
            assert failure["state"] == "failed"
            assert failure["result"] == dict(
                error="Ungültige Werkzeugparameter.", inputSchema=expected["lumen_project_source_read"]
            )
            assert SENSITIVE not in json.dumps(failure["result"])
            source = history[0]["result"]["sources"][0]
            arguments = {key: source[key] for key in failure["result"]["inputSchema"]["required"]}
            decision = dict(action="tool", tool="lumen_project_source_read", arguments=arguments)
        else:
            assert index == 3 and history[-1]["state"] == "completed"
            assert "Measured value 37" in history[-1]["result"]["text"]
            decision = dict(action="answer", text="Project source: measured value 37")
        return httpx.Response(
            200,
            json={
                "info": {"role": "assistant", "time": {"completed": 1}, "structured": decision},
                "parts": [],
            },
        )

    monkeypatch.setattr(
        engine.httpx, "Client", lambda **kwargs: client_type(transport=httpx.MockTransport(handle), **kwargs)
    )
    monkeypatch.setattr(
        engine.httpx,
        "AsyncClient",
        lambda **kwargs: async_client_type(transport=httpx.MockTransport(handle), **kwargs),
    )
    task_execution.execute(job["id"])
    saved = client.get("/api/tasks/" + job["id"]).json()
    assert saved["state"] == "completed", saved.get("error")
    assert saved["result"] == "Project source: measured value 37" and len(requests) == 4
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT name,state,error,result FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id",
            (job["id"],),
        ).fetchall()
    assert [row["state"] for row in rows] == ["completed", "failed", "completed"]
    assert rows[1]["error"] == "Ungültige Werkzeugparameter."
    assert rows[1]["result"] == dict(
        error=rows[1]["error"], inputSchema=expected["lumen_project_source_read"]
    )


@pytest.mark.parametrize(
    "arguments", [{"id": SENSITIVE, "unexpected": SENSITIVE}, {"id": str(uuid4()), "unexpected": SENSITIVE}]
)
def test_nonproject_validation_feedback_is_only_static_schema_and_keeps_http_errors_unchanged(
    isolated_database, arguments
):
    client, user = account()
    job = client.post(
        "/api/tasks", json=dict(prompt="Synthetic note request", idempotency_key=str(uuid4()))
    ).json()
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
            (job["id"],),
        ).fetchone()
    call_id = uuid4()
    result = tools.execute(task, "lumen_notes_read", arguments, call_id, lambda: None)
    expected = tools.TOOLS["lumen_notes_read"]["model"].model_json_schema()
    assert result == dict(error="Ungültige Werkzeugparameter.", inputSchema=expected)
    assert SENSITIVE not in json.dumps(result)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT state,error,result FROM assistant_tool_calls WHERE id=%s", (call_id,)
        ).fetchone()
    assert row == dict(state="failed", error="Ungültige Werkzeugparameter.", result=result)
    missing = tools.execute(task, "lumen_notes_read", {"id": str(uuid4())}, uuid4(), lambda: None)
    assert set(missing) == {"error"} and missing["error"] != "Ungültige Werkzeugparameter."
