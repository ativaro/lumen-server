import native_worker
"""Missing optional storage must not take the control plane or conversation down."""

from uuid import uuid4

import pytest

from database import connection
from native_worker import execute
from test_auth import account
from test_storage import configure, native_data


def test_offline_storage_keeps_chat_and_settings_available(
    monkeypatch, tmp_path, isolated_database
):
    client, user = account()
    native_data(client, monkeypatch, tmp_path / "local")
    identity = configure(client, user, monkeypatch, tmp_path, "filesystem")
    for category in ("data", "app_data", "vault", "backup"):
        client.put("/api/storage/classes/" + category, json={"target_id": identity}).raise_for_status()
    root = tmp_path / "nas"
    root.rename(tmp_path / "disconnected")
    monkeypatch.setattr("native_worker.respond", lambda *args: '{"action":"answer","text":"Ich bin weiterhin erreichbar."}')
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The structured decision route.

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
            "/api/files",
            files={"file": ("blocked.txt", b"must not land locally", "text/plain")},
        )
        assert upload.status_code == 503
        first = None
        for index, prompt in enumerate(("Bist du da?", "Und die Einstellungen?")):
            if index:
                root.mkdir()  # An empty mountpoint is not the external disk.
            response = client.post("/api/tasks", json={
                "prompt": prompt,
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
            "prompt": "Wieder da?",
            "idempotency_key": str(uuid4()), "parent_id": task_id,
        })
        response.raise_for_status()
        execute(response.json()["id"])
        completed = client.get("/api/tasks/" + response.json()["id"]).json()
        assert completed["state"] == "completed" and completed["artifact_id"]
        assert client.get("/api/files/" + completed["artifact_id"] + "/content").text == "Ich bin weiterhin erreichbar."


@pytest.mark.parametrize("kind,expected", [("assistant", "completed"), ("text_transform", "failed")])
def test_only_optional_chat_files_tolerate_storage_errors(
    monkeypatch, tmp_path, isolated_database, kind, expected
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The structured decision route.
    client, user = account()
    monkeypatch.setattr("native_worker.respond", lambda *args: '{"action":"answer","text":"Antwort"}')
    response = client.post("/api/tasks", json={
        "prompt": "Probe", "kind": kind,
        "idempotency_key": str(uuid4()),
    })
    response.raise_for_status()
    with connection() as db:
        # No room is left for the result file (507); an unreachable disk (503) is covered above.
        db.execute("UPDATE storage_targets SET reserve_bytes=9000000000000000,reserve_percent=0")
    execute(response.json()["id"])
    task = client.get("/api/tasks/" + response.json()["id"]).json()
    assert task["state"] == expected
    assert task["artifact_id"] is None
