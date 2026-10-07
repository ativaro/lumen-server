from test_auth import account
from server.db import connection


def test_organize_files_preserves_versions_and_isolates_access(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, u = account()
    reader, r = account()
    stranger, other = account()
    space = owner.post("/api/workspaces", json={"title": "Files check"}).json()["id"]
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (space, r["id"]))
    folder = owner.post("/api/file-folders", params={"workspace": space}, json={"name": "Studio"}).json()
    foreign = stranger.post(
        "/api/file-folders", params={"workspace": str(other["workspace_id"])}, json={"name": "Private"}
    ).json()

    def upload(name="first.txt", content=b"first", **values):
        return owner.post(
            "/api/files", data={"workspace": space, **values}, files={"file": (name, content, "text/plain")}
        )

    def edit(row, **values):
        return owner.patch(
            "/api/files/" + row["id"],
            json={
                "name": row["name"],
                "revision": row["revision"],
                "folder_id": row["folder_id"],
                "trashed": row["trashed"],
                **values,
            },
        )

    first = upload().json()
    second = upload(content=b"second", replaces=first["id"]).json()
    moved = edit(second, name="renamed.txt", folder_id=folder["id"])
    assert moved.status_code == 200
    assert edit(second, name="stale.txt").status_code == 409
    moved = moved.json()
    assert edit(moved, folder_id=foreign["id"]).status_code == 404
    assert (
        reader.patch(
            "/api/files/" + moved["id"], json={"name": "bad.txt", "revision": moved["revision"]}
        ).status_code
        == 403
    )
    assert stranger.put("/api/files/" + moved["id"] + "/favorite", json={"favorite": True}).status_code == 404
    assert reader.put("/api/files/" + moved["id"] + "/favorite", json={"favorite": True}).status_code == 200
    assert reader.get("/api/files", params={"workspace": space}).json()[0]["favorite"] is True
    assert owner.get("/api/files", params={"workspace": space}).json()[0]["favorite"] is False
    restored = owner.post(
        "/api/files/" + first["id"] + "/restore", params={"replaces": moved["id"]}, json={}
    ).json()
    assert restored["name"] == "renamed.txt" and restored["folder_id"] == folder["id"]
    assert owner.get("/api/files/" + restored["id"] + "/content").content == b"first"
    trashed = edit(restored, trashed=True).json()
    assert owner.get("/api/files", params={"workspace": space}).json() == []
    assert len(owner.get("/api/files", params={"workspace": space, "trash": True}).json()) == 1
    replacement = upload("renamed.txt", folder=folder["id"]).json()
    assert edit(trashed, trashed=False).status_code == 409
    assert edit(trashed, trashed=False, name="recovered.txt").status_code == 200
    assert len(owner.get("/api/files/" + trashed["id"] + "/versions").json()) == 3
    assert owner.get("/api/files/" + trashed["id"] + "/activity").json()
    assert stranger.get("/api/files/" + trashed["id"] + "/activity").status_code == 404
    assert owner.get("/api/files-storage", params={"workspace": space}).json()["used"] == 21
    assert stranger.get("/api/file-folders", params={"workspace": space}).status_code == 403
    assert upload(folder=foreign["id"]).status_code == 404
    assert edit(replacement, name="../bad").status_code == 422
