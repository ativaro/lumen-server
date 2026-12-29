"""A storage destination that a server restore brought back lies on this server: the objects are read, written and
cleaned up in the server data, the destination keeps its kind, and nothing goes to the old storage."""
import hashlib
import json
import shutil
from uuid import uuid4

import native_worker
from database import connection
from service_keys import cipher
from test_auth import account
from test_storage import native_restart


def place(folder, key):
    return folder / hashlib.sha256(key.encode()).hexdigest()


def test_a_destination_a_restore_brought_back_is_served_from_this_server(monkeypatch, tmp_path, isolated_database, request):
    root = tmp_path / "external"
    root.mkdir()
    (root / ".lumen-storage").write_text("held-volume")
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"held": {"path": str(root), "marker": "held-volume"}}))
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    created = client.post("/api/storage/targets", json={"name": "NAS", "kind": "filesystem", "root": "held"})
    assert created.status_code == 200, created.text
    target = created.json()["id"]
    assert client.put("/api/storage/classes/data", json={"target_id": target}).status_code == 200
    data = tmp_path / "server"
    monkeypatch.setenv("LUMEN_DATA", str(data))
    native_restart(request, data)

    def upload(name, content):
        response = client.post("/api/files", files={"file": (name, content, "text/plain")})
        assert response.status_code == 200, response.text
        return response.json()["id"]

    first = upload("first.txt", b"first content")
    assert place(root / target, first).read_bytes() == b"first content"

    for kind in ("filesystem", "s3"):
        # What the restore does: the objects lie in the server data, the destination is marked and keeps its kind.
        held = data / "held" / target
        if kind == "filesystem":
            held.mkdir(parents=True)
            place(root / target, first).rename(place(held, first))
            shutil.rmtree(root)
            with connection() as db:
                db.execute("UPDATE storage_targets SET config_cipher='held:'||config_cipher WHERE id=%s", (target,))
        else:
            # An S3 destination whose address this server does not allow: without the mark it cannot be reached.
            settings = dict(endpoint="http://gone.invalid", bucket="gone", region="x", access_key="a",
                            secret_key="b", prefix="")
            with connection() as db:
                db.execute("UPDATE storage_targets SET kind='s3',config_cipher=%s WHERE id=%s",
                           ("held:" + cipher().encrypt(json.dumps(settings).encode()).decode(), target))

        response = client.get("/api/files/" + first + "/content")
        assert response.status_code == 200, response.text
        assert response.content == b"first content"
        later = upload(kind + ".txt", b"written after the restore " + kind.encode())
        assert place(held, later).read_bytes() == b"written after the restore " + kind.encode()
        assert client.get("/api/files/" + later + "/content").status_code == 200

        listed = next(row for row in client.get("/api/storage").json()["targets"] if row["id"] == target)
        assert listed["held"] and listed["kind"] == kind
        assert listed["capacity"]["state"] != "unavailable" and not listed["capacity"]["dedicated"]
        assert client.post("/api/storage/targets/" + target + "/check", json={}).status_code == 200
        # A destination for device backups or the vault has to be somewhere else; this one no longer is.
        refused = client.put("/api/storage/classes/backup", json={"target_id": target})
        assert refused.status_code == 409, refused.text

        place(held, "replaced").write_bytes(b"old version")
        with connection() as db:
            db.execute("INSERT INTO storage_gc(target_id,key) VALUES(%s,'replaced')", (target,))
        assert native_worker.collect_deleted() == 1
        assert not place(held, "replaced").exists() and place(held, first).exists()

    changed = client.put("/api/storage/targets/" + target + "/credentials", json={"access_key": "c", "secret_key": "d"})
    assert changed.status_code == 400 and "Zurückholen" in changed.json()["detail"], changed.text
    assert not root.exists()
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('vault',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
                   (target,))
    # The vault that used this destination goes on: an entry is saved there, in the server data, and read back.
    assert client.get("/api/vault/storage").json()["ready"]
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"synthetic ciphertext"
    entry = str(uuid4())
    saved = client.post("/api/vault/personal/versions/" + entry, content=blob)
    assert saved.status_code == 200, saved.text
    assert client.get("/api/vault/personal/versions/" + entry + "/content").content == blob
    assert any(path.read_bytes() == blob for path in held.iterdir())
