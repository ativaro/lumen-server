import json
from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_private_idempotent_tools_free_goal_proposal():
    a, user = account()
    b, _ = account()
    body = {"goal": "請檢查我的文件", "idempotency_key": uuid4().hex}
    first = a.post("/api/code-library/creation-plan", json=body)
    assert first.status_code == 200, first.text
    task = first.json()
    url = "/api/code-library/creation-plan/" + task["id"]
    assert a.post("/api/code-library/creation-plan", json=body).json()["id"] == task["id"]
    assert a.post("/api/code-library/creation-plan", json={**body, "goal": "Anders"}).status_code == 409
    assert a.get(url).status_code == 409
    assert b.get(url).status_code == 404
    value = dict(
        kind="tool",
        title="Prüfen",
        prompt=body["goal"],
        reason="Wiederverwenden",
        checks=["Fehlende Felder nennen"],
    )
    with connection() as db:
        row = db.execute("SELECT * FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert row["actor_id"] == user["id"] and row["kind"] == "text_transform"
        assert not row["tools_enabled"] and not row["attachments"] and not row["service_refs"]
        assert body["goal"] in row["prompt"]
        db.execute(
            "UPDATE tasks SET state='completed',result=%s WHERE id=%s", (json.dumps(value), task["id"])
        )
    assert a.get(url).json() == value
    with connection() as db:
        db.execute(
            "UPDATE tasks SET result=%s WHERE id=%s", (json.dumps({**value, "kind": "shell"}), task["id"])
        )
    assert a.get(url).status_code == 422
    assert a.post("/api/code-library/creation-plan", json={**body, "goal": "x" * 8001}).status_code == 422
    assert a.post("/api/code-library/creation-plan", json={**body, "idempotency_key": "bad\0key"}).status_code == 422
    assert a.get("/api/code-library").json()["items"] == []


def test_goal_contract_rejects_extra_fields_and_empty_values():
    client, _ = account()
    value = dict(
        kind="routine",
        title="Routine",
        prompt="Fasse jeden Morgen den ausgewählten Text zusammen",
        reason="Wiederkehrende Schritte",
        checks=["Ergebnis sichtbar"],
    )
    task = client.post("/api/code-library/creation-plan", json={"goal": "A goal", "idempotency_key": uuid4().hex}).json()
    assert "ZIEL" in task["prompt"]
    url = "/api/code-library/creation-plan/" + task["id"]
    for change, status in (({}, 200), ({"checks": []}, 422), ({"prompt": None}, 422), ({"grant": "all"}, 422),
                           ({"title": "x" * 161}, 422), ({"kind": {}}, 422)):
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (json.dumps({**value, **change}), task["id"]))
        response = client.get(url)
        assert response.status_code == status, change
        assert status != 200 or response.json() == value
