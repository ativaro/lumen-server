"""Real runner/HTTP payload and persisted failures; synthetic model replies, no provider."""

import json
from uuid import uuid4
import httpx
import pytest
import tool_dispatch as tools
import native_worker as task_execution
from database import connection
from test_auth import account
from test_project_chat import setup, start

SENSITIVE = "synthetic-sensitive-value-must-not-appear-in-validation-feedback"


def text_catalogue(payload):
    encoded = payload["system"].split("Available application tools: ", 1)[1]
    return json.JSONDecoder().raw_decode(encoded)[0]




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
