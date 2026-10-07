from test_auth import account


def test_idempotent_submission_and_cross_user_status():
    a, u = account()
    b, v = account()
    payload = {
        "workspace_id": str(u["workspace_id"]),
        "prompt": "Erstelle einen Bericht.",
        "idempotency_key": "intent-1",
        "kind": "summary",
    }
    first = a.post("/api/tasks", json=payload)
    assert first.status_code == 200, first.text
    again = a.post("/api/tasks", json=payload)
    assert again.json()["id"] == first.json()["id"]
    payload["prompt"] = "Anderer Auftrag"
    assert a.post("/api/tasks", json=payload).status_code == 409
    assert b.get("/api/tasks/" + first.json()["id"]).status_code == 404


def test_upload_download_scoped():
    a, u = account()
    b, v = account()
    upload = a.post(
        "/api/files",
        data={"workspace": str(u["workspace_id"])},
        files={"file": ("hello.txt", b"Hello Lumen", "text/plain")},
    )
    assert upload.status_code == 200, upload.text
    file_id = upload.json()["id"]
    assert a.get("/api/files/" + file_id + "/content").content == b"Hello Lumen"
    assert b.get("/api/files/" + file_id + "/content").status_code == 404


def test_summary_completes_without_browser():
    from server.worker import execute

    a, u = account()
    a.post(
        "/api/documents",
        json={
            "workspace_id": str(u["workspace_id"]),
            "title": "Kleine Idee",
            "ai_allowed": True,
            "body": "Lumen auf dem Server",
            "kind": "note",
        },
    )
    task = a.post(
        "/api/tasks",
        json={
            "workspace_id": str(u["workspace_id"]),
            "prompt": "Notizen zusammenstellen",
            "kind": "summary",
            "idempotency_key": "summary-1",
        },
    ).json()
    execute(task["id"])
    result = a.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed", result
    assert "Kleine Idee" in result["result"]
