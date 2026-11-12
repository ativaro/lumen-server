from test_auth import account


def test_idempotent_submission_and_cross_user_status():
    a, u = account()
    b, v = account()
    payload = {
        "prompt": "Erstelle einen Bericht.",
        "idempotency_key": "intent-1",
        "kind": "summary",
    }
    first = a.post("/api/tasks", json=payload)
    assert first.status_code == 200, first.text
    again = a.post("/api/tasks", json=payload)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == first.json()["id"]
    payload["prompt"] = "Anderer Auftrag"
    assert a.post("/api/tasks", json=payload).status_code == 409
    assert b.get("/api/tasks/" + first.json()["id"]).status_code == 404


def test_upload_download_scoped():
    a, u = account()
    b, v = account()
    upload = a.post(
        "/api/files",
        files={"file": ("hello.txt", b"Hello Lumen", "text/plain")},
    )
    assert upload.status_code == 200, upload.text
    file_id = upload.json()["id"]
    assert a.get("/api/files/" + file_id + "/content").content == b"Hello Lumen"
    assert b.get("/api/files/" + file_id + "/content").status_code == 404


def test_summary_completes_without_browser(monkeypatch):
    from server.task_execution import execute
    def respond(task, context, check, progress):
        raise AssertionError("A summary must use the local note reader, not a model.")

    monkeypatch.setattr("server.task_execution.respond", respond)
    a, u = account()
    created = a.post(
        "/api/documents",
        json={
            "title": "Kleine Idee",
            "ai_allowed": True,
            "body": "Lumen auf dem Server",
            "kind": "note",
        },
    )
    assert created.status_code == 200, created.text
    submitted = a.post(
        "/api/tasks",
        json={
            "prompt": "Notizen zusammenstellen",
            "kind": "summary",
            "idempotency_key": "summary-1",
        },
    )
    assert submitted.status_code == 200, submitted.text
    task = submitted.json()
    execute(task["id"])
    response = a.get("/api/tasks/" + task["id"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["state"] == "completed", result
    assert "Kleine Idee" in result["result"]
    assert "Lumen auf dem Server" in result["result"]
