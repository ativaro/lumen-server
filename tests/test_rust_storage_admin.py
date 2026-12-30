"""vault2: native storage administration keeps admin-only access, texts, status codes and formats."""
import hashlib
import io
import json
from uuid import uuid4

import object_store as storage
from database import connection
from test_auth import account
from test_storage import native_data

INVALID = "Bitte prüfe deine Eingaben."


def admin(monkeypatch, tmp_path, roots=("nas",), separate=True):
    """``separate=False`` shares the scenario's local data folder with the native owner."""
    if not separate:
        monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    client, user = account()
    if separate:
        native_data(client, monkeypatch, tmp_path / "local")
    configured = {}
    for name in roots:
        root = tmp_path / name
        root.mkdir()
        (root / ".lumen-storage").write_text("marker-" + name)
        configured[name] = {"path": str(root), "marker": "marker-" + name, "title": name.upper()}
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps(configured))
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    return client, user


def test_every_route_is_admin_only_and_needs_a_browser_session(isolated_database):
    from test_container_release import STORAGE_ADMIN

    stranger, _ = account()
    for method, path in STORAGE_ADMIN:
        path = path.replace("{id}", str(uuid4()))
        # Without a body: refused before it is read, a late one ends the line the next request goes out on.
        response = stranger.request(method, path)
        assert response.status_code == 403, (method, path)
        assert response.json()["detail"] == "Nur für die Serververwaltung.", (method, path)
        anonymous, _ = account()
        anonymous.cookies.clear()
        assert anonymous.request(method, path).status_code == 401, (method, path)


def test_s3_without_an_update_service_survives_restart(isolated_database, rust_server, tmp_path):
    from contextlib import closing
    import boto3
    from moto.server import ThreadedMotoServer
    from test_rust_api import auth
    from test_rust_server_updates import admin as owner

    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    try:
        host, port = server.get_host_and_port()
        url = f"http://{host}:{port}"
        with closing(boto3.client("s3", endpoint_url=url, region_name="us-east-1",
                                 aws_access_key_id="test", aws_secret_access_key="fixture")) as s3:
            s3.create_bucket(Bucket="archive")
        rust_server.rust_env.update(LUMEN_DEPLOYMENT_MANAGER="helm", LUMEN_UPDATER_ADDRESS="",
                                    LUMEN_UPDATER_SOCKET=str(tmp_path / "absent.sock"))
        rust_server.rust_restart()
        client, _ = owner()
        headers = auth(client)
        assert rust_server.get("/api/server-backup", headers=headers).json() == {"available": False}
        payload = dict(name="Archive", kind="s3", endpoint=url + "/", bucket="archive",
                       access_key="test", secret_key="fixture")
        response = rust_server.post("/api/storage/targets", headers=headers, json=payload)
        assert response.status_code == 200, response.text
        identity = response.json()["id"]
        path = "/api/storage/targets/" + identity
        before = storage.target(identity)["config_cipher"]
        assert url not in before
        rust_server.rust_restart()
        assert rust_server.get(path, headers=headers).json()["endpoint"] == url
        assert rust_server.post(path + "/check", headers=headers, json={}).status_code == 200
        assert storage.target(identity)["config_cipher"] == before
    finally:
        server.stop()


def test_settings_shape_order_and_capacity(monkeypatch, tmp_path, isolated_database):
    client, user = admin(monkeypatch, tmp_path, roots=("second", "first"))
    state = client.get("/api/storage")
    assert state.status_code == 200, state.text
    body = state.json()
    assert set(body) == {"targets", "classes", "roots", "external_only"}
    assert body["roots"] == [{"id": "second", "name": "SECOND"}, {"id": "first", "name": "FIRST"}]
    assert body["external_only"] is False
    targets = {t["id"]: t for t in body["targets"]}
    assert set(targets["local-data"]) == {"id", "name", "kind", "checked_at", "budget_bytes", "reserve_bytes",
                                          "reserve_percent", "encryption_enabled", "held", "files", "devices", "capacity"}
    assert not targets["local-data"]["held"]  # only a place whose files a restored server holds
    local = targets["local-data"]["capacity"]
    assert local["dedicated"] is False and local["state"] in ("ok", "warning", "full")
    assert isinstance(local["free"], int) and isinstance(local["total"], int) and local["reserve"] >= 0
    legacy = targets["local-backup"]["capacity"]
    assert legacy["state"] == "legacy" and legacy["free"] is None and legacy["dedicated"] is False
    assert body["classes"]["data"] == "local-data"
    assert "config_cipher" not in state.text
    # Every device is born with the old destination in its row. Only one that really backed up there counts as on it,
    # so that a new installation can see that nothing was ever stored there.
    device = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO devices(id,user_id,name,token_hash) VALUES(%s,%s,'synthetic',%s)", (device, user["id"], device))
    on_old = lambda: {t["id"]: t for t in client.get("/api/storage").json()["targets"]}["local-backup"]["devices"]  # noqa: E731
    assert on_old() == 0
    with connection() as db:
        db.execute("UPDATE devices SET last_backup=now() WHERE id=%s", (device,))
    assert on_old() == 1


def test_texts_and_status_codes_match_the_python_router(monkeypatch, tmp_path, isolated_database):
    client, _ = admin(monkeypatch, tmp_path)
    detail = lambda response: (response.status_code, response.json()["detail"])  # noqa: E731
    post = lambda payload: detail(client.post("/api/storage/targets", json=payload))  # noqa: E731
    assert post({}) == (422, INVALID)
    assert post({"name": "x", "kind": "local"}) == (422, INVALID)
    assert post({"name": "x", "kind": "filesystem", "root": "nas", "extra": 1}) == (422, INVALID)
    assert post({"name": "x", "kind": "s3", "prefix": "bad prefix"}) == (422, INVALID)
    assert post({"name": "x", "kind": "filesystem", "root": "elsewhere"}) == (
        400, "Dieses Verzeichnis ist nicht für Lumen freigegeben.")
    for endpoint in ("", "s3.example", "file:///tmp", "http://user@example.org", "https://name:p@example.org",
                     "https://@example.org", "https://example.org/dir", "https://example.org/bucket/..",
                     "https://example.org?key", "https://example.org#part", "https://s3.example:65536",
                     "https:///missing", "https://bad host", "https://host\\folder"):
        assert post({"name": "x", "kind": "s3", "endpoint": endpoint, "bucket": "bucket", "access_key": "a",
                     "secret_key": "b"}) == (400, "Gib die S3-Adresse mit https:// oder http:// ohne Zugangsdaten und Pfad ein.")
    for bucket, key in (("B", "a"), ("ok-bucket", "")):
        assert post({"name": "x", "kind": "s3", "endpoint": "https://s3.example", "bucket": bucket,
                     "access_key": key, "secret_key": "b"}) == (400, "Bucket und beide Zugangsschlüssel sind erforderlich.")
    assert post({"name": "   ", "kind": "filesystem", "root": "nas"}) == (400, "Ein Name ist erforderlich.")
    created = client.post("/api/storage/targets", json={"name": " NAS ", "kind": "filesystem", "root": "nas"})
    assert created.status_code == 200, created.text
    identity = created.json()["id"]
    # Credential encryption stays readable by the remaining Python storage library.
    row = storage.target(identity)
    assert row["name"] == "NAS" and row["config"] == {"root": "nas"} and row["checked_at"]
    assert row["budget_bytes"] == 8388607 << 30, "a mounted folder starts without a budget"
    assert list((tmp_path / "nas").iterdir()) and not list((tmp_path / "nas" / identity).iterdir())
    assert client.get("/api/storage/targets/" + identity).json() == {
        "endpoint": "", "bucket": "", "prefix": "", "region": "", "root": "nas"}
    put = lambda path, payload: detail(client.put("/api/storage" + path, json=payload))  # noqa: E731
    assert put("/classes/unknown", {"target_id": identity}) == (422, INVALID)
    assert put("/classes/data", {"target_id": ""}) == (422, INVALID)
    assert put("/classes/data", {"target_id": "missing"}) == (503, "Speicherziel nicht verfügbar.")
    for category, target in (("data", "local-backup"), ("backup", "local-data")):
        assert put("/classes/" + category, {"target_id": target}) == (
            400, "Dieses lokale Ziel gehört zur anderen Speicherklasse.")
    for category in ("photos", "vault"):
        assert client.put("/api/storage/classes/" + category, json={"target_id": "local-data"}).status_code == 200
    keys = {"access_key": "a", "secret_key": "b"}
    assert put("/targets/" + identity + "/credentials", keys) == (400, "Nur S3-Ziele verwenden diese Zugangsschlüssel.")
    assert put("/targets/" + identity + "/credentials", {"access_key": "a"}) == (422, INVALID)
    assert put("/targets/local-backup/encryption", {"enabled": True}) == (
        400, "Restic verwaltet die Verschlüsselung dieses Ziels selbst.")
    assert put("/targets/" + identity + "/encryption", {"enabled": 1}) == (422, INVALID)
    edit = dict(name="NAS", budget_bytes=2 * 1024**2, reserve_bytes=0, reserve_percent=0, encryption_enabled=False)
    assert put("/targets/local-backup", edit) == (
        400, "Dieses frühere Sicherungsziel ist nur für Wiederherstellungen verfügbar.")
    assert put("/targets/" + identity, {**edit, "credentials": keys}) == (
        400, "Nur S3-Ziele verwenden diese Zugangsschlüssel.")
    assert put("/targets/" + identity, {**edit, "reserve_percent": 91}) == (422, INVALID)
    assert put("/targets/" + identity + "/limits", {"budget_bytes": 1048575, "reserve_bytes": 0,
                                                    "reserve_percent": 0}) == (422, INVALID)
    limits = client.put("/api/storage/targets/" + identity + "/limits",
                        json={"budget_bytes": 1048576, "reserve_bytes": 5, "reserve_percent": 7, "ignored": 1})
    assert limits.json() == {"ok": True}
    row = storage.target(identity)
    assert (row["budget_bytes"], row["reserve_bytes"], row["reserve_percent"]) == (1048576, 5, 7)
    assert detail(client.get("/api/storage/targets/missing")) == (503, "Speicherziel nicht verfügbar.")
    assert detail(client.post("/api/storage/targets/missing/check")) == (503, "Speicherziel nicht verfügbar.")
    assert detail(client.post("/api/storage/encrypt/not-a-uuid")) == (422, INVALID)
    assert detail(client.post("/api/storage/encrypt/" + str(uuid4()))) == (404, "Datei nicht erreichbar.")
    (tmp_path / "nas" / ".lumen-storage").write_text("changed")
    assert detail(client.post("/api/storage/targets/" + identity + "/check")) == (
        503, "Speicherkennung fehlt oder stimmt nicht. Kein lokaler Ersatzspeicher wird verwendet.")


def test_encryption_pending_lists_plaintext_files_until_encrypted(monkeypatch, tmp_path, isolated_database):
    client, user = admin(monkeypatch, tmp_path, separate=False)
    identity, plain = str(uuid4()), b"pending plaintext"
    digest = hashlib.sha256(plain).hexdigest()
    with connection() as db:
        db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version) "
                   "VALUES(%s,%s,%s,'pending.txt','text/plain',%s,%s,%s,1)",
                   (identity, user["data_owner"], user["id"], len(plain), digest, identity))
        db.execute("INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('local-data',%s,%s,%s)",
                   (identity, len(plain), digest))
    storage.RawObjects(storage.target("local-data")).put(identity, io.BytesIO(plain))
    assert {"id": identity, "name": "pending.txt", "size": len(plain)} in client.get("/api/storage/encryption-pending").json()
    assert client.post("/api/storage/encrypt/" + identity).json() == {"ok": True}
    assert identity not in [row["id"] for row in client.get("/api/storage/encryption-pending").json()]
    with connection() as db:
        row = db.execute("SELECT storage_key FROM files WHERE id=%s", (identity,)).fetchone()
        assert row["storage_key"] == "encrypted-" + identity
        assert db.execute("SELECT 1 FROM storage_gc WHERE target_id='local-data' AND key=%s", (identity,)).fetchone()
    with storage.Objects(storage.target("local-data")).open("encrypted-" + identity) as stream:
        assert stream.read() == plain
