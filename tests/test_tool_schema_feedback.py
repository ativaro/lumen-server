"""Real runner/HTTP payload and persisted failures; synthetic model replies, no provider."""

import json
from uuid import uuid4
import pytest
import tool_dispatch as tools
from database import connection
from test_auth import account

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
    # The model reads a refused call as its result; the seam answers it with the refusal status.
    def told(arguments, call):
        reply = tools._dispatch(task, "execute", name="lumen_notes_read", arguments=arguments, call=str(call))
        return reply["result"] if set(reply) == {"refused", "result"} else reply
    result = told(arguments, call_id)
    expected = tools.TOOLS["lumen_notes_read"]["inputSchema"]
    # Field and reason, never a value from the arguments.
    unknown = "Ungültige Werkzeugparameter: die Eingabe enthält ein unbekanntes Feld (erlaubt: "
    assert result["error"].startswith(unknown) and result == dict(error=result["error"], inputSchema=expected)
    assert SENSITIVE not in json.dumps(result)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT state,error,result FROM assistant_tool_calls WHERE id=%s", (call_id,)
        ).fetchone()
    assert row == dict(state="failed", error=result["error"], result=result)
    missing = told({"id": str(uuid4())}, uuid4())
    assert set(missing) == {"error"} and not missing["error"].startswith("Ungültige Werkzeugparameter")
