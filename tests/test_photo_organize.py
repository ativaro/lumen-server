from test_auth import account
from test_photos import configure, upload, png


def test_duplicate_scope_compare_bulk_trash_restore_and_revision(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, outsider = account()
    a = upload(owner, user["workspace_id"], "a.png")
    b = upload(owner, user["workspace_id"], "b.png")
    different = upload(owner, user["workspace_id"], "different.png", data=png(25))
    secret = upload(other, outsider["workspace_id"])
    workspace = str(user["workspace_id"])
    groups = owner.get("/api/photos/duplicates", params={"workspace": workspace}).json()["items"]
    assert len(groups) == 1 and groups[0]["count"] == 2
    compared = owner.get(
        "/api/photos", params={"workspace": workspace, "digest": groups[0]["sha256"]}
    ).json()["items"]
    assert {p["id"] for p in compared} == {a["id"], b["id"]}
    body = {
        "workspace_id": workspace,
        "files": [{"id": p["id"], "revision": p["revision"]} for p in (a, b)],
        "action": "trash",
    }
    assert other.post("/api/photos/organize", json=body).status_code == 403
    assert (
        owner.post(
            "/api/photos/organize",
            json={**body, "files": body["files"] + [{"id": secret["id"], "revision": 1}]},
        ).status_code
        == 409
    )
    assert (
        owner.post(
            "/api/photos/organize",
            json={**body, "files": [body["files"][0], {**body["files"][1], "revision": 99}]},
        ).status_code
        == 409
    )
    assert not owner.get("/api/files/" + a["id"]).json()["trashed"]
    response = owner.post("/api/photos/organize", json=body)
    assert response.status_code == 200, response.text
    assert owner.get("/api/photos/duplicates", params={"workspace": workspace}).json()["items"] == []
    assert (
        owner.get("/api/photos", params={"workspace": workspace}).json()["items"][0]["id"] == different["id"]
    )
    assert owner.post("/api/photos/organize", json={**body, "action": "restore"}).status_code == 409
    restored = {**body, "action": "restore", "files": [{"id": p["id"], "revision": 2} for p in (a, b)]}
    assert owner.post("/api/photos/organize", json=restored).status_code == 200
    assert (
        owner.get("/api/photos/duplicates", params={"workspace": workspace}).json()["items"][0]["count"] == 2
    )


def test_album_bulk_and_atomic_restore_conflict(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    workspace = str(user["workspace_id"])
    a = upload(client, workspace, "a.png")
    b = upload(client, workspace, "b.png")
    album = client.post("/api/photos/albums", params={"workspace": workspace}, json={"title": "Batch"}).json()
    body = {
        "workspace_id": workspace,
        "files": [{"id": p["id"], "revision": 1} for p in (a, b)],
        "action": "album-add",
        "album_id": album["id"],
    }
    assert client.post("/api/photos/organize", json=body).status_code == 200
    assert client.get("/api/photos/albums/" + album["id"]).json()["count"] == 2
    assert client.post("/api/photos/organize", json={**body, "action": "album-remove"}).status_code == 200
    assert client.get("/api/photos/albums/" + album["id"]).json()["count"] == 0
    trash = {**body, "action": "trash", "album_id": None}
    assert client.post("/api/photos/organize", json=trash).status_code == 200
    upload(client, workspace, "b.png", data=png(30))
    restore = {**trash, "action": "restore", "files": [{"id": p["id"], "revision": 2} for p in (a, b)]}
    assert client.post("/api/photos/organize", json=restore).status_code == 409
    assert client.get("/api/files/" + a["id"]).json()["trashed"]


def test_restore_rejects_trashed_destination_atomically(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    workspace = str(user["workspace_id"])
    folder = client.post(
        "/api/file-folders", params={"workspace": workspace}, json={"name": "Destination", "parent_id": configure(client, workspace)}
    ).json()
    a = upload(client, workspace, "a.png", folder=folder["id"])
    b = upload(client, workspace, "b.png")
    body = {
        "workspace_id": workspace,
        "files": [{"id": p["id"], "revision": 1} for p in (a, b)],
        "action": "trash",
    }
    assert client.post("/api/photos/organize", json=body).status_code == 200
    response = client.patch(
        "/api/file-folders/" + folder["id"],
        json={"name": "Destination", "parent_id": None, "revision": folder["revision"], "trashed": True},
    )
    assert response.status_code == 200, response.text
    body["action"] = "restore"
    body["files"] = [{"id": p["id"], "revision": 2} for p in (a, b)]
    assert client.post("/api/photos/organize", json=body).status_code == 409
    assert all(client.get("/api/files/" + p["id"]).json()["trashed"] for p in (a, b))


def test_series_reuses_pictus_grouping_without_crossing_folders_or_access(monkeypatch, tmp_path):
    from uuid import uuid4
    from server.db import connection
    from server.worker import execute
    from psycopg.types.json import Jsonb

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, outsider = account()
    workspace = str(user["workspace_id"])
    files = [upload(owner, workspace, f"series-{n}.png", data=png(16 + n)) for n in range(7)]
    secret = upload(other, outsider["workspace_id"], "secret.png")
    folder = owner.post(
        "/api/file-folders", params={"workspace": workspace}, json={"name": "Elsewhere", "parent_id": configure(owner, workspace)}
    ).json()
    base = {"captured_local": "2026:10:09 10:00:00", "make": "Test", "model": "Demo"}
    for file in files + [secret]:
        client = other if file == secret else owner
        task = client.post(f"/api/photos/{file['id']}/process", json={"request_id": str(uuid4())}).json()
        execute(task["id"])
    with connection() as db:
        for file in files + [secret]:
            db.execute(
                "UPDATE photos SET width=16,height=12,metadata=%s WHERE file_id=%s", (Jsonb(base), file["id"])
            )
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], files[2]["id"]))
        db.execute(
            "UPDATE photos SET metadata=%s WHERE file_id=%s",
            (Jsonb({**base, "model": "Different"}), files[3]["id"]),
        )
        db.execute("UPDATE photos SET width=20 WHERE file_id=%s", (files[4]["id"],))
        db.execute(
            "UPDATE photos SET metadata=%s WHERE file_id=%s",
            (Jsonb({**base, "captured_local": "2026:02:31 10:00:00"}), files[5]["id"]),
        )
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (files[6]["id"],))
    assert other.get("/api/photos/series", params={"workspace": workspace}).status_code == 403
    response = owner.get("/api/photos/series", params={"workspace": workspace})
    assert response.status_code == 200, response.text
    groups = response.json()["items"]
    assert len(groups) == 1 and groups[0]["count"] == 2
    compared = owner.get("/api/photos", params={"workspace": workspace, "series": groups[0]["id"]}).json()[
        "items"
    ]
    assert {p["id"] for p in compared} == {p["id"] for p in files[:2]}
    assert (
        owner.get("/api/photos/series", params={"workspace": workspace, "after": groups[0]["id"]}).json()[
            "items"
        ]
        == []
    )
    assert owner.get("/api/photos", params={"workspace": workspace, "series": "bad"}).status_code == 422
    # A new version or trash operation must invalidate membership immediately.
    with connection() as db:
        db.execute("UPDATE files SET current=false WHERE id=%s", (files[1]["id"],))
    assert owner.get("/api/photos/series", params={"workspace": workspace}).json()["items"] == []
