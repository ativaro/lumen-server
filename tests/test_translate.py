import pytest
from uuid import uuid4
from test_auth import account
from server.worker import execute


def test_translation_modes_use_only_requested_text_and_persist_results(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    workspace = str(user["workspace_id"])
    owner.post(
        "/api/documents",
        json=dict(
            title="Private memory",
            body="Unrelated personal information",
            kind="memory",
            confirmed=True,
        ),
    )
    calls = []

    def respond(task, context, *args):
        calls.append((task, context))
        return "Translated 日本語"

    monkeypatch.setattr("server.worker.respond", respond)
    for mode in ("translate", "rewrite", "correct"):
        body = dict(
            text="Original 日本語 العربية",
            mode=mode,
            language="Ελληνικά",
            style="formal",
            idempotency_key=str(uuid4()),
        )
        response = owner.post("/api/translate", json=body)
        assert response.status_code == 200
        task = response.json()
        assert task["kind"] == "text_transform"
        assert other.get("/api/tasks/" + task["id"]).status_code == 404
        assert "workspace_id" not in task
        assert owner.post("/api/translate", json=body).json()["id"] == task["id"]
        execute(task["id"])
        result = owner.get("/api/tasks/" + task["id"]).json()
        assert result["state"] == "completed" and result["artifact_id"]
        assert calls[-1][1] == ""
        assert "Original 日本語 العربية" in calls[-1][0]["prompt"]
    assert owner.post("/api/translate", json={**body, "mode": "translate", "language": ""}).status_code == 422
    assert owner.post("/api/translate", json={**body, "text": "x" * 18001}).status_code == 422


pytestmark = pytest.mark.usefixtures("isolated_database")
