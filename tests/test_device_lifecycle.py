import json
import os
from pathlib import Path
import io
import base64
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from object_store import Objects, target
from native_worker import collect_deleted
from test_auth import account
from test_backup_recovery import paired
from test_storage import KINDS, configure


def stored_backup(destination, device, owner, content):
    """The repository rows the native restic endpoint records for one object."""
    import hashlib

    Objects(destination).put(f"backups/{owner}/{device}/config", io.BytesIO(content))
    with connection() as db:
        db.execute("INSERT INTO storage_backup_objects(device_id,path,size,sha256) VALUES(%s,'config',%s,%s)",
                   (device, len(content), hashlib.sha256(content).hexdigest()))


def test_disconnect_preserves_visible_device_and_scopes_retry():
    client, _ = account()
    outsider, _ = account()
    device, bridge = paired(client, "Desktop")
    path = "/api/devices/" + device["id"]
    assert outsider.get(path + "/disconnection").status_code == 404
    assert outsider.delete(path).status_code == 404
    preview = bridge.get("/bridge/disconnect").json()
    assert preview["backup"]["state"] == "undecided" and not preview["revoked"]
    assert bridge.post("/bridge/disconnect").json()["device_id"] == device["id"]
    assert bridge.post("/bridge/disconnect").status_code == 200
    assert bridge.get("/bridge/me").status_code == 401
    assert bridge.get("/bridge/disconnect").status_code == 401
    row = client.get("/api/devices").json()[0]
    assert row["revoked"] and row["disconnected_at"] and row["backup_disposition"] == "undecided"
    assert client.delete(path + "?remove=true").status_code == 200
    assert client.get("/api/devices").json() == []
    assert client.get("/api/devices?include_removed=true").json()[0]["id"] == device["id"]
    backup = TestClient(app, headers={"Authorization": "Bearer " + device["backup_token"]})
    assert backup.post("/bridge/disconnect").status_code == 401


def test_backup_decision_requires_owner_revocation_and_confirmation():
    client, _ = account()
    outsider, _ = account()
    device, _ = paired(client, "Old desktop")
    path = "/api/devices/" + device["id"]
    choice = dict(decision="delete", confirm_name="Old desktop")
    assert client.post(path + "/backup-disposition", json=choice).status_code == 409
    client.delete(path)
    assert outsider.post(path + "/backup-disposition", json=choice).status_code == 404
    assert (
        client.post(path + "/backup-disposition", json=dict(choice, confirm_name="wrong")).status_code == 422
    )
    assert client.post(path + "/backup-disposition", json=dict(decision="retain")).status_code == 200
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "retain"
    assert client.post(path + "/backup-disposition", json=choice).status_code == 200
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "operator_required"


def test_incomplete_backup_inventory_is_not_reported_as_deleted(vault_storage):
    client, _ = account()
    device, _ = paired(client, "Incomplete")
    with connection() as db:
        db.execute("UPDATE devices SET backup_target=%s WHERE id=%s", (vault_storage, device["id"]))
        db.execute(
            "INSERT INTO storage_backup_objects(device_id,path,size,sha256) VALUES(%s,'config',1,%s)",
            (device["id"], "0" * 64),
        )
    path = "/api/devices/" + device["id"]
    client.delete(path)
    result = client.post(
        path + "/backup-disposition", json=dict(decision="delete", confirm_name="Incomplete")
    )
    assert result.status_code == 409
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "undecided"


@pytest.mark.parametrize("kind", KINDS)
def test_backup_delete_uses_existing_gc_and_never_deletes_account_or_other_device(
    vault_storage, monkeypatch, tmp_path, kind
):
    client, user = account()
    device, bridge = paired(client, "Retired")
    other, _ = paired(client, "Current")
    storage = vault_storage if kind == "filesystem" else configure(client, user, monkeypatch, tmp_path, kind)
    destination = target(storage)
    with connection() as db:
        db.execute(
            "UPDATE devices SET backup_target=%s WHERE id=ANY(%s)",
            (storage, [device["id"], other["id"]]),
        )
    for dev in (device, other):
        stored_backup(destination, dev["id"], user["id"], b"encrypted backup")
    Objects(destination).put("unrelated-account-object", io.BytesIO(b"keep"))
    path = "/api/devices/" + device["id"]
    before = client.get(path + "/disconnection").json()
    assert before["backup"]["objects"] == 1 and before["backup"]["bytes"] == 16
    client.delete(path)
    grant = client.post(
        "/api/backups/" + device["id"] + "/recovery", json={"target_device": other["id"]}
    ).json()
    choice = dict(decision="delete", confirm_name="Retired")
    assert client.post(path + "/backup-disposition", json=choice).status_code == 409
    client.delete("/api/backups/recovery/" + grant["id"])
    assert client.post(path + "/backup-disposition", json=choice).status_code == 200
    assert client.post(path + "/backup-disposition", json=choice).status_code == 200
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "deleting"
    assert (
        client.post(
            "/api/backups/" + device["id"] + "/recovery", json={"target_device": other["id"]}
        ).status_code
        == 409
    )
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    assert (
        TestClient(app, headers={"Authorization": auth})
        .post("/backup/" + device["id"] + "/config", content=b"bad")
        .status_code
        == 401
    )
    from fastapi import HTTPException

    # integ: the collector is native; an unverifiable destination (marker gone) keeps the deletion pending.
    if kind == "filesystem":
        # The vault_storage fixture's root on the source-object volume.
        marker = Path(json.loads(os.environ["LUMEN_STORAGE_ROOTS"])["vault-fixture"]["path"]) / ".lumen-storage"
        marker.rename(marker.with_suffix(".off"))
    else:
        # The worker must retry a failed delete on the original destination when it comes back.
        from service_keys import cipher
        offline = dict(destination["config"], endpoint="http://127.0.0.1:1")
        with connection() as db:
            db.execute("UPDATE storage_targets SET config_cipher=%s WHERE id=%s",
                       (cipher().encrypt(json.dumps(offline).encode()).decode(), storage))
    collect_deleted()
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "deleting"
    if kind == "filesystem":
        marker.with_suffix(".off").rename(marker)
    else:
        with connection() as db:
            db.execute("UPDATE storage_targets SET config_cipher=%s WHERE id=%s",
                       (destination["config_cipher"], storage))
    collect_deleted()
    assert client.get(path + "/disconnection").json()["backup"]["state"] == "deleted"
    with pytest.raises(HTTPException) as missing:
        Objects(destination).open(f"backups/{user['id']}/{device['id']}/config")
    assert missing.value.status_code == 404
    assert (
        Objects(destination).open(f"backups/{user['id']}/{other['id']}/config").read() == b"encrypted backup"
    )
    assert Objects(destination).open("unrelated-account-object").read() == b"keep"
