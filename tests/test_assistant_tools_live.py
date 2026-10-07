"""Opt-in real model -> app tool -> isolated note -> model answer, with no personal data."""

import os
from uuid import uuid4
import pytest
from test_engine_live import live_engine  # noqa: F401
from server import worker

pytestmark = pytest.mark.skipif(
    not os.getenv("LUMEN_LIVE_MODEL_ORIGIN"), reason="Explicit isolated model fixture required"
)


def test_model_discovers_and_reads_server_note(live_engine):  # noqa: F811
    client, user, _ = live_engine
    marker = "wolke-" + uuid4().hex[:8]
    response = client.post(
        "/api/documents",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            title="Werkzeugprobe",
            body="Der Prüfwert lautet " + marker,
            ai_allowed=True,
        ),
    )
    assert response.status_code == 200
    task = client.post(
        "/api/tasks",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            prompt="Suche meine freigegebene Notiz Werkzeugprobe, lies sie und nenne mir den Prüfwert daraus.",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    worker.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed", result.get("error")
    assert marker in result["result"], result["result"]
    rows = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert any(r["name"] == "lumen_notes_search" and r["state"] == "completed" for r in rows)
    assert any(r["name"] == "lumen_notes_read" and r["state"] == "completed" for r in rows)
    print(
        "PASS: real model discovered tools, searched and read the synthetic note, then answered with the exact unseen value."
    )


def test_model_uses_server_metrics_for_english_request(live_engine):  # noqa: F811
    client, user, _ = live_engine
    task = client.post(
        "/api/tasks",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            prompt="Check the actual RAM usage of this server and report it briefly.",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    worker.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed", result.get("error")
    rows = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert rows and all(r["name"] == "lumen_system_status" and r["state"] == "completed" for r in rows)
    assert result["result"]
    print("PASS: real model chose server metrics for an English request, without note access or mutations.")
