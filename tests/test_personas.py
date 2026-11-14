from engine_transport_fixture import engine_wire as engine_wire
import json
import hashlib
from uuid import uuid4
import httpx
import pytest
from test_auth import account
from database import connection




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




