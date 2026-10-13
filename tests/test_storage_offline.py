"""Missing optional storage must not take the control plane or conversation down."""

from uuid import uuid4

import pytest

from server.db import connection
from server.worker import execute
from test_auth import account
from test_storage import configure


def test_offline_storage_keeps_chat_and_settings_available(
    monkeypatch, tmp_path, isolated_database
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    client, user = account()
    identity = configure(client, user, monkeypatch, tmp_path, "filesystem")
    for category in ("data", "app_data", "vault", "backup"):
        client.put("/api/storage/classes/" + category, json={"target_id": identity}).raise_for_status()
    root = tmp_path / "nas"
    root.rename(tmp_path / "disconnected")
    monkeypatch.setattr("server.worker.respond", lambda *args: '{"action":"answer","text":"Ich bin weiterhin erreichbar."}')
    monkeypatch.setattr("server.native_tools.enabled", lambda task: False)

    with client:  # Run application startup with the configured disk already absent.
        assert client.get("/api/status").json()["ready"]
        assert client.get("/api/me").status_code == 200
        state = client.get("/api/storage").json()
        assert next(t for t in state["targets"] if t["id"] == identity)["capacity"]["state"] == "unavailable"
        assert state["classes"]["app_data"] == identity
        client.put(
            f"/api/storage/targets/{identity}/limits",
            json={"budget_bytes": 1073741824, "reserve_bytes": 0, "reserve_percent": 0},
        ).raise_for_status()
        upload = client.post(
            "/api/files", data={"workspace": str(user["workspace_id"])},
            files={"file": ("blocked.txt", b"must not land locally", "text/plain")},
        )
        assert upload.status_code == 503
        first = None
        for index, prompt in enumerate(("Bist du da?", "Und die Einstellungen?")):
            if index:
                root.mkdir()  # An empty mountpoint is not the external disk.
            response = client.post("/api/tasks", json={
                "workspace_id": str(user["workspace_id"]), "prompt": prompt,
                "idempotency_key": str(uuid4()), "parent_id": first,
            })
            response.raise_for_status()
            task_id = response.json()["id"]
            execute(task_id)
            task = client.get("/api/tasks/" + task_id).json()
            assert task["state"] == "completed", task.get("error")
            assert task["result"] == "Ich bin weiterhin erreichbar."
            assert task["artifact_id"] is None
            first = first or task_id
        assert len(client.get("/api/tasks/" + task_id + "/history").json()) == 2
        with connection() as db:
            assert db.execute("SELECT count(*) n FROM files").fetchone()["n"] == 0
            assert db.execute("SELECT count(*) n FROM events WHERE kind='task.artifact_unavailable'").fetchone()["n"] == 2
        assert not list(root.iterdir())
        root.rmdir()
        (tmp_path / "disconnected").rename(root)
        state = client.get("/api/storage").json()
        assert next(t for t in state["targets"] if t["id"] == identity)["capacity"]["state"] != "unavailable"
        response = client.post("/api/tasks", json={
            "workspace_id": str(user["workspace_id"]), "prompt": "Wieder da?",
            "idempotency_key": str(uuid4()), "parent_id": task_id,
        })
        response.raise_for_status()
        execute(response.json()["id"])
        completed = client.get("/api/tasks/" + response.json()["id"]).json()
        assert completed["state"] == "completed" and completed["artifact_id"]
        assert client.get("/api/files/" + completed["artifact_id"] + "/content").text == "Ich bin weiterhin erreichbar."


@pytest.mark.parametrize("kind,status,expected", [
    ("assistant", 503, "completed"), ("assistant", 507, "completed"),
    ("assistant", 403, "failed"), ("assistant", 409, "failed"),
    ("summary", 503, "failed"),
])
def test_only_optional_chat_files_tolerate_storage_errors(
    monkeypatch, tmp_path, isolated_database, kind, status, expected
):
    from fastapi import HTTPException

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    client, user = account()
    monkeypatch.setattr("server.native_tools.enabled", lambda task: False)
    monkeypatch.setattr("server.worker.respond", lambda *args: '{"action":"answer","text":"Antwort"}')

    def unavailable(*args, **kwargs):
        raise HTTPException(status, "synthetic storage error")

    monkeypatch.setattr("server.files.result_artifact", unavailable)
    response = client.post("/api/tasks", json={
        "workspace_id": str(user["workspace_id"]), "prompt": "Probe", "kind": kind,
        "idempotency_key": str(uuid4()),
    })
    response.raise_for_status()
    execute(response.json()["id"])
    task = client.get("/api/tasks/" + response.json()["id"]).json()
    assert task["state"] == expected
    assert task["artifact_id"] is None
