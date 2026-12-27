import json
from urllib.parse import urlsplit
from uuid import uuid4
import pytest
from database import connection
from test_auth import account

SECRET = "synthetic-service-secret-321"
pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture(autouse=True)
def isolated_service_key(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "keys" / "key"))


def setup_service(monkeypatch, always=False):
    owner, user = account()
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s) ON CONFLICT DO NOTHING", ("https://service.test", user["id"]))
    config = {
        "id": str(uuid4()),
        "title": "Synthetic service",
        "origin": "https://service.test",
        "token_secret": SECRET,
        "always_on": always,
        "operations": [
            {"id": "status", "title": "Read status", "path": "/api/status"},
            {"id": "change", "title": "Change selected item", "path": "/api/item/1", "method": "PATCH"},
        ],
    }
    saved = owner.post("/api/services", json=config)
    assert saved.status_code == 200, saved.text
    assert SECRET not in saved.text
    return owner, user, config






def test_separate_key_restore_and_encrypted_owner_binding(monkeypatch, rust_server):
    import os
    from pathlib import Path
    from cryptography.fernet import Fernet
    from test_rust_api import auth

    owner, user, service = setup_service(monkeypatch)
    path = Path(os.environ["LUMEN_SERVICE_KEY_FILE"])
    key = path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    path.unlink()
    # Asked directly: the clients of these tests create a missing key before every request.
    assert rust_server.get("/api/services", headers=auth(owner)).status_code == 423
    # Under another key nothing can be read: every access says so and none is used; the right key brings all back.
    path.write_bytes(Fernet.generate_key())
    path.chmod(0o600)
    assert owner.get("/api/services").json() == []
    assert owner.get("/api/services/mcp").json()[0]["broken"] == "Lässt sich nicht lesen. Neu verbinden oder entfernen."
    path.write_bytes(key)
    assert [row["id"] for row in owner.get("/api/services").json()] == [service["id"]]
    path.chmod(0o644)
    assert owner.get("/api/services").status_code == 423
    path.chmod(0o600)
    assert owner.get("/api/services").status_code == 200
    with connection() as db:
        db.execute("UPDATE service_access SET origin='https://other.test' WHERE id=%s", (service["id"],))
    # The binding holds for each access: this one is left out, not used, and named as broken.
    assert owner.get("/api/services").json() == []
    broken, = owner.get("/api/services/mcp").json()
    assert broken["broken"] == "Die Zuordnung dieses Dienstzugangs ist ungültig."
