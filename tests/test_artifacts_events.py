import json
import os
from pathlib import Path
from uuid import uuid4

from test_auth import account
from server import storage
from server.db import connection
from server.engine import cipher
from server.task_execution import execute
def test_result_is_real_scoped_artifact_and_symlink_cannot_escape(monkeypatch, tmp_path, isolated_database):
    local = Path("/tmp") / ("lumen-artifact-local-" + str(uuid4()))
    monkeypatch.setenv("LUMEN_DATA", str(local))
    a, user = account()
    b, _ = account()
    volume = tmp_path / "dedicated"
    volume.mkdir()
    (volume / ".lumen-storage").write_text("artifact-fixture")
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"artifact-fixture": {
        "path": str(volume), "marker": "artifact-fixture"}}))
    target_id = str(uuid4())
    with connection() as db:
        db.execute("""INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent)
          VALUES(%s,'Artifact fixture','filesystem',%s,clock_timestamp(),0,0)""",
          (target_id, cipher().encrypt(json.dumps({"root": "artifact-fixture"}).encode()).decode()))
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target_id,))
    target = storage.target(target_id)
    assert storage.dedicated(target) == target
    with storage.RawObjects(target).directory() as fd:
        assert os.fstat(fd).st_dev != local.stat().st_dev
    monkeypatch.setenv("LUMEN_EXTERNAL_CONTENT_ONLY", "true")
    source = a.post("/api/documents", json={"kind": "note", "title": "Artifact source",
                                           "body": "Synthetic source material", "ai_allowed": True})
    assert source.status_code == 200, source.text
    calls = []

    def model(task, context, check, progress):
        calls.append(task["id"])
        raise AssertionError("A summary must use the existing local note reader, not a model")

    monkeypatch.setattr("server.task_execution.respond", model)
    created = a.post("/api/tasks", json={"prompt": "Report", "kind": "summary",
                                        "context_ids": [source.json()["id"]], "idempotency_key": str(uuid4())})
    assert created.status_code == 200, created.text
    task = created.json()
    assert "id" in task and "workspace_id" not in task
    execute(task["id"])
    detail = a.get("/api/tasks/" + task["id"])
    assert detail.status_code == 200, detail.text
    result = detail.json()
    identity = result["artifact_id"]
    assert identity and result["state"] == "completed"
    assert "Artifact source" in result["result"] and "Synthetic source material" in result["result"]
    content = a.get("/api/files/" + identity + "/content")
    assert content.status_code == 200 and content.content == result["result"].encode()
    assert b.get("/api/tasks/" + task["id"]).status_code == 404
    assert b.get("/api/files/" + identity + "/content").status_code == 404
    execute(task["id"])
    replay = a.get("/api/tasks/" + task["id"]).json()
    assert replay["artifact_id"] == identity and replay["result"] == result["result"] and replay["revision"] == result["revision"]
    assert not calls
    assert a.get("/api/files").json() == []
    assert a.get("/api/files/" + identity).json()["purpose"] == "task_result"
    with connection() as db:
        row = db.execute("SELECT storage_target,coalesce(storage_key,id::text) AS storage_key FROM files WHERE id=%s", (identity,)).fetchone()
        assert db.execute("SELECT count(*) n FROM files WHERE purpose='task_result'").fetchone()["n"] == 1
    assert row["storage_target"] == target_id
    saved = storage.RawObjects(storage.target(row["storage_target"]))
    secret = tmp_path / "private"
    secret.write_text("NOT SHARED")
    with saved.directory() as fd:
        key = saved.key(row["storage_key"])
        os.unlink(key, dir_fd=fd)
        os.symlink(secret, key, dir_fd=fd)
        assert a.get("/api/files/" + identity + "/content").status_code == 404
        os.unlink(key, dir_fd=fd)
        os.mkfifo(key, dir_fd=fd)
        assert a.get("/api/files/" + identity + "/content").status_code == 404
