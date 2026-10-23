from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_backup_recovery import paired


def report(bridge, count=1):
    rows = [{"snapshot_id": f"{i:064x}",
             "captured_at": (datetime.now(timezone.utc) - timedelta(days=i)).isoformat(),
             "logical_bytes": 1000 + i, "files": 10 + i} for i in range(count)]
    result = bridge.post("/bridge/backup-catalogue", json={"snapshots": rows})
    assert result.status_code == 200, result.text
    return rows


def test_catalogue_owner_pagination_marks_and_no_plaintext():
    owner, _ = account()
    outsider, _ = account()
    device, bridge = paired(owner, "Backup desktop")
    rows = report(bridge, 17)
    assert outsider.get("/api/backups/catalogue").json()["total"] == 0
    page = owner.get("/api/backups/catalogue?limit=6&offset=6").json()
    assert page["total"] == 17 and len(page["items"]) == 6
    assert page["items"][0]["snapshot_id"] == rows[6]["snapshot_id"]
    path = f"/api/backups/{device['id']}/snapshots/{rows[0]['snapshot_id']}/mark"
    assert outsider.post(path, json={"pinned": True}).status_code == 404
    assert owner.post(path, json={"pinned": True, "label": "Vor Update"}).status_code == 200
    report(bridge, 1)
    marked = owner.get("/api/backups/catalogue?pinned=true&query=Update").json()
    assert marked["total"] == 1 and marked["items"][0]["label"] == "Vor Update"
    text = owner.get("/api/backups/catalogue").text
    assert "backup_token" not in text and "token_cipher" not in text
    assert owner.get("/api/backups/catalogue?query=%").json()["total"] == 0
    assert owner.get("/api/backups/catalogue?limit=101").status_code == 422
    with connection() as db:
        db.execute("UPDATE devices SET backup_disposition='delete' WHERE id=%s", (device["id"],))
    assert bridge.post("/bridge/backup-catalogue", json={"snapshots": rows[:1]}).status_code == 409
    assert owner.get("/api/backups/catalogue").json()["total"] == 0


def test_full_checks_and_history_remain_distinct_from_backup_completion():
    owner, _ = account()
    outsider, _ = account()
    device, bridge = paired(owner, "Checks")
    report(bridge, 3)
    run = {"run": str(uuid4()), "operation": "backup", "state": "running"}
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    assert bridge.post("/bridge/backup-status", json={**run, "state": "completed"}).status_code == 200
    assert owner.get("/api/backups/catalogue?checked=true").json()["total"] == 0
    run = {"run": str(uuid4()), "operation": "check", "state": "running", "full_check": True}
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    assert bridge.post("/bridge/backup-status", json={**run, "state": "completed"}).status_code == 200
    assert owner.get("/api/backups/catalogue?checked=true").json()["total"] == 3
    result = owner.get("/api/backups/overview").json()
    assert result["devices"][0]["snapshot_count"] == 3
    assert result["devices"][0]["stored_bytes"] is None
    assert len(result["history"]) == 2
    assert {r["operation"] for r in result["history"]} == {"backup", "check"}
    assert outsider.get("/api/backups/overview").json()["history"] == []
    report(bridge, 4)
    assert owner.get("/api/backups/catalogue?checked=false").json()["total"] == 1


def test_catalogue_validates_metadata_and_device_capability():
    owner, _ = account()
    device, bridge = paired(owner, "Validation")
    good = report(bridge)[0]
    for change in [
        {"snapshot_id": "../outside"}, {"logical_bytes": -1}, {"logical_bytes": True},
        {"captured_at": "2050-01-01T00:00:00Z"}, {"captured_at": "2026-01-01T00:00:00"},
    ]:
        assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [{**good, **change}]}).status_code == 422
    assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [good] * 501}).status_code == 422
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'backup') WHERE id=%s", (device["id"],))
    assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [good]}).status_code == 403
