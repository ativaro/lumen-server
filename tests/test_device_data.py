from uuid import uuid4
import pytest
from database import connection
from test_auth import account
from test_backup_recovery import paired

# Owner-granted data areas; the native registry keeps all other capabilities.
AREAS = ("projects", "notes", "drive", "drive_sharing", "vault_sync", "memory", "memory_sync", "backup", "device_control",
         "tasks", "artifacts", "preferences_sync", "inbox", "household", "services", "photos", "code", "notifications", "translate", "media", "chat")
pytestmark = pytest.mark.usefixtures("isolated_database")




def test_owner_can_share_retained_data_with_multiple_fresh_devices():
    owner, user = account()
    old, retired = paired(owner, "Old PC")
    note = str(uuid4())
    assert retired.post("/bridge/notes/" + note, json=dict(revision=0, title="Keep", body="Local and server copy")).status_code == 200
    assert retired.post("/bridge/disconnect").status_code == 200
    assert retired.get("/bridge/notes/" + note).status_code == 401
    path = "/api/devices/" + old["id"] + "/data-access"
    previous = owner.get(path).json()
    assert previous["revoked"]
    assert owner.put(path, json=dict(areas=previous["areas"], revision=previous["revision"])).status_code == 409
    assert any(d["id"] == old["id"] and d["revoked"] for d in owner.get("/api/devices").json())
    for name in ("Replacement PC", "Additional PC"):
        device, bridge = paired(owner, name)
        assert device["token"] != old["token"] and device["id"] != old["id"]
        path = "/api/devices/" + device["id"] + "/data-access"
        current = owner.get(path).json()
        blocked = owner.put(path, json=dict(areas=[], revision=current["revision"])).json()
        assert bridge.get("/bridge/notes/" + note).status_code == 403
        assert owner.put(path, json=dict(areas=["notes"], revision=blocked["revision"])).status_code == 200
        assert bridge.get("/bridge/notes/" + note).json()["body"] == "Local and server copy"
    with connection(user["id"]) as db:
        assert db.execute("SELECT body FROM documents WHERE id=%s", (note,)).fetchone()["body"] == "Local and server copy"
