from uuid import uuid4
import pytest
from server.db import connection
from server.devices import CAPABILITIES
from test_auth import account
from test_backup_recovery import paired

# Owner-granted data areas; the native registry keeps all other capabilities.
AREAS = ("projects", "notes", "drive", "drive_sharing", "vault_sync", "memory", "memory_sync", "backup", "device_control",
         "tasks", "artifacts", "preferences_sync", "inbox", "household", "services", "photos", "code", "notifications", "translate", "media")
pytestmark = pytest.mark.usefixtures("isolated_database")


def test_area_assignment_preserves_other_rights_and_handles_concurrent_edits():
    owner, _ = account()
    outsider, _ = account()
    device, bridge = paired(owner, "New PC")
    path = "/api/devices/" + device["id"] + "/data-access"
    current = owner.get(path).json()
    assert set(current["areas"]) == set(AREAS) & set(CAPABILITIES)
    assert outsider.get(path).status_code == 404
    assert outsider.put(path, json=dict(areas=[], revision=current["revision"])).status_code == 404
    assert bridge.get(path).status_code == 401
    assert bridge.put(path, json=dict(areas=[], revision=current["revision"])).status_code == 403
    assert owner.put(path, json=dict(areas=["system_read"], revision=0)).status_code == 422
    selected = dict(areas=["notes"], revision=current["revision"])
    saved = owner.put(path, json=selected)
    assert saved.status_code == 200 and saved.json()["revision"] > current["revision"]
    assert owner.put(path, json=selected).json() == saved.json()
    caps = bridge.get("/bridge/me").json()["capabilities"]
    assert set(caps) == (set(CAPABILITIES) - set(AREAS)) | {"notes"}
    assert bridge.get("/bridge/notes").status_code == 200
    for route in ("/bridge/projects", "/bridge/drive/inventory", "/bridge/memories", "/bridge/vault"):
        assert bridge.get(route).status_code == 403, route
    assert owner.put(path, json=dict(areas=["drive"], revision=current["revision"])).status_code == 409
    assert owner.get(path).json()["areas"] == ["notes"]
    # New areas require an explicit owner grant, never implicit default expansion.
    all_areas = owner.put(path, json=dict(areas=list(AREAS), revision=saved.json()["revision"]))
    assert all_areas.status_code == 200
    assert set(all_areas.json()["areas"]) == set(AREAS)
    assert set(bridge.get("/bridge/me").json()["capabilities"]) == (set(CAPABILITIES) - set(AREAS)) | set(AREAS)
    full = owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": CAPABILITIES})
    assert full.status_code == 200  # The full current capability set must fit its validator.
    assert owner.put(path, json=dict(areas=[], revision=saved.json()["revision"])).status_code == 409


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
