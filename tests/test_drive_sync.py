from uuid import uuid4
from test_auth import account
from test_project_sync import paired


def test_drive_folders_inventory_replay_and_conflicts(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, u = account()
    other, _ = account()
    client, device = paired(owner, ["drive"])
    denied, _ = paired(owner, [])
    workspace = str(u["workspace_id"])
    params = {"workspace": workspace}
    assert denied.get("/bridge/drive/inventory", params=params).status_code == 403

    def folder(name, parent=None):
        response = client.post(
            "/bridge/drive/folders", params=params, json=dict(id=str(uuid4()), name=name, parent_id=parent)
        )
        assert response.status_code == 200, response.text
        return response.json()

    root = folder("Docs")
    child = folder("Nested", root["id"])
    sibling = folder("Docs", root["id"])
    assert other.get("/api/drive/inventory", params=params).status_code == 403
    assert (
        client.post(
            "/bridge/drive/folders/" + root["id"], json=dict(name="Docs", parent_id=child["id"], revision=1)
        ).status_code
        == 409
    )
    first = client.get("/bridge/drive/inventory", params=params).json()
    assert len(first["folders"]) == 3
    key = str(uuid4())

    def upload(data=b"first", **kw):
        import hashlib

        return client.post(
            "/bridge/drive/upload",
            data=dict(
                workspace=workspace,
                request_id=key,
                sha256=hashlib.sha256(data).hexdigest(),
                folder=child["id"],
                **kw,
            ),
            files={"file": ("sample.txt", data, "text/plain")},
        )

    response = upload()
    assert response.status_code == 200, response.text
    row = response.json()
    assert upload().json()["id"] == row["id"]
    assert upload(b"different").status_code == 409
    assert client.get("/bridge/drive/files/" + row["id"] + "/content").content == b"first"
    assert denied.get("/bridge/drive/files/" + row["id"] + "/content").status_code == 403
    changed = client.get("/bridge/drive/changes", params={**params, "cursor": first["cursor"]}).json()
    assert len(changed["items"]) == 1 and changed["items"][0]["family"] == row["family"]
    assert (
        client.get(
            "/bridge/drive/changes", params={**params, "cursor": "1:" + str(uuid4()) + ":0"}
        ).status_code
        == 409
    )
    moved = owner.patch(
        "/api/files/" + row["id"],
        json=dict(name="renamed.txt", folder_id=sibling["id"], revision=row["revision"]),
    ).json()
    # Renaming preserves the family, and a stale content upload cannot overwrite metadata.
    assert moved["family"] == row["family"]
    edits = dict(name=moved["name"], folder_id=moved["folder_id"], revision=moved["revision"], trashed=True)
    trash = client.post("/bridge/drive/files/" + moved["id"], json=edits)
    assert trash.status_code == 200, trash.text
    assert (
        client.post("/bridge/drive/files/" + moved["id"], json=edits).json()["revision"]
        == trash.json()["revision"]
    )
    changed = client.get("/bridge/drive/changes", params={**params, "cursor": changed["cursor"]}).json()
    assert changed["items"][0]["trashed"]
    deleted = client.post(
        "/bridge/drive/folders/" + sibling["id"],
        json=dict(name="Docs", parent_id=root["id"], revision=1, trashed=True),
    )
    assert deleted.status_code == 200, deleted.text
    # Restoring into a deleted folder is blocked, rather than hiding a recovered file.
    assert (
        owner.patch(
            "/api/files/" + row["id"],
            json=dict(name="sample.txt", folder_id=sibling["id"], revision=trash.json()["revision"]),
        ).status_code
        == 404
    )
    renamed = client.post(
        "/bridge/drive/folders/" + child["id"], json=dict(name="Renamed", parent_id=None, revision=1)
    )
    assert renamed.status_code == 200, renamed.text
    assert (
        client.post(
            "/bridge/drive/folders/" + child["id"], json=dict(name="Stale", parent_id=None, revision=1)
        ).status_code
        == 409
    )
    # Complete inventory includes tombstones and is paginated by stable family, not version ID.
    import hashlib

    for n in range(3):
        response = client.post(
            "/bridge/drive/upload",
            data=dict(workspace=workspace, request_id=str(uuid4()), sha256=hashlib.sha256(b"x").hexdigest()),
            files={"file": (f"{n}.txt", b"x")},
        )
        assert response.status_code == 200, response.text
    seen = []
    after = None
    while True:
        page = client.get(
            "/bridge/drive/inventory", params={**params, "limit": 2, **({"after": after} if after else {})}
        ).json()
        seen.extend(r["family"] for r in page["items"])
        after = page["next"]
        if not after:
            break
    assert len(seen) == len(set(seen)) == 4


def test_inventory_exceeds_legacy_limit_and_catches_concurrent_insert():
    from server.db import connection
    from server.content import event

    owner, user = account()
    client, _ = paired(owner, ["drive"])
    workspace = user["workspace_id"]
    identifiers = [uuid4() for _ in range(1005)]
    with connection() as db:
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO files(id,family,workspace_id,author_id,name,mime,size,sha256) VALUES(%s,%s,%s,%s,%s,'text/plain',0,%s)",
                [(i, i, workspace, user["id"], str(i) + ".txt", "0" * 64) for i in identifiers],
            )
    first = client.get("/bridge/drive/inventory", params={"workspace": str(workspace), "limit": 500}).json()
    inserted = uuid4()
    with connection() as db:
        db.execute(
            "INSERT INTO files(id,family,workspace_id,author_id,name,mime,size,sha256) VALUES(%s,%s,%s,%s,'during-snapshot.txt','text/plain',0,%s)",
            (inserted, inserted, workspace, user["id"], "0" * 64),
        )
        event(db, workspace, "file.created", {"id": str(inserted), "family": str(inserted)})
    found = {r["family"] for r in first["items"]}
    after = first["next"]
    while after:
        page = client.get(
            "/bridge/drive/inventory", params={"workspace": str(workspace), "limit": 500, "after": after}
        ).json()
        found.update(r["family"] for r in page["items"])
        after = page["next"]
    changes = client.get(
        "/bridge/drive/changes", params={"workspace": str(workspace), "cursor": first["cursor"]}
    ).json()
    found.update(r["family"] for r in changes["items"])
    assert len(found) == 1006 and {str(i) for i in identifiers} <= found


def test_drive_default_pairing_upgrade_and_opt_out():
    from pathlib import Path
    from fastapi.testclient import TestClient
    from server.app import app
    from server.db import connection, migrate

    owner, user = account()
    other, foreign = account()
    device = owner.post("/api/devices", json={"name": "Default desktop"}).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    assert client.get("/bridge/drive/spaces").status_code == 200
    assert client.get("/bridge/drive/inventory", params={"workspace": str(foreign["workspace_id"])}).status_code == 403
    endpoint = "/api/devices/" + device["id"] + "/permissions"
    assert owner.put(endpoint, json={"capabilities": ["desktop"]}).status_code == 200
    assert client.get("/bridge/drive/spaces").status_code == 403
    # Reproduce an older database just before the one-time upgrade.
    minimal, _ = paired(owner, ["backup"])
    with connection() as db:
        db.execute(Path("server/migrations/065_drive_pairing_default.sql").read_text())
    assert client.get("/bridge/drive/spaces").status_code == 200
    assert minimal.get("/bridge/drive/spaces").status_code == 403
    assert owner.put(endpoint, json={"capabilities": ["desktop"]}).status_code == 200
    migrate()
    assert client.get("/bridge/drive/spaces").status_code == 403
    assert owner.put(endpoint, json={"capabilities": ["desktop", "drive"]}).status_code == 200
    assert client.get("/bridge/drive/spaces").status_code == 200
    owner.delete("/api/devices/" + device["id"])
    assert client.get("/bridge/drive/spaces").status_code == 401
