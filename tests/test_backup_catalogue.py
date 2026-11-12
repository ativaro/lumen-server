from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import threading

import pytest

from server.db import connection
from test_auth import account
from test_backup_recovery import paired, rest as rest

pytestmark = pytest.mark.usefixtures("isolated_database")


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
        assert not db.execute("SELECT has_table_privilege('lumen_app','backup_snapshots','SELECT') AS allowed").fetchone()["allowed"]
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
    assert bridge.post("/bridge/backup-status", json={**run, "phase": "verify"}).status_code == 200
    report(bridge, 4)
    assert bridge.post("/bridge/backup-status", json={**run, "state": "completed"}).status_code == 200
    assert owner.get("/api/backups/catalogue?checked=true").json()["total"] == 3
    result = owner.get("/api/backups/overview").json()
    assert result["devices"][0]["snapshot_count"] == 4
    assert result["devices"][0]["stored_bytes"] is None
    assert len(result["history"]) == 2
    assert {r["operation"] for r in result["history"]} == {"backup", "check"}
    assert outsider.get("/api/backups/overview").json()["history"] == []
    report(bridge, 4)
    assert owner.get("/api/backups/catalogue?checked=false").json()["total"] == 1
    run = {"run": str(uuid4()), "operation": "restore", "state": "running"}
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    with connection() as db:
        db.execute("UPDATE backup_activity SET updated=now()-interval '20 minutes' WHERE run=%s", (run['run'],))
    assert owner.get('/api/backups/overview').json()['history'][0]['reporting_stale'] is True
    assert bridge.post("/bridge/backup-status", json={**run, "state": "completed"}).status_code == 200
    assert owner.get('/api/backups/overview').json()['history'][0]['reporting_stale'] is False


def test_catalogue_validates_metadata_and_device_capability():
    owner, _ = account()
    device, bridge = paired(owner, "Validation")
    good = report(bridge)[0]
    for change in [
        {"snapshot_id": "../outside"}, {"logical_bytes": -1}, {"logical_bytes": True},
        {"captured_at": "2050-01-01T00:00:00Z"}, {"captured_at": "2026-01-01T00:00:00"},
        {"paths": ["/private/path"]},
    ]:
        assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [{**good, **change}]}).status_code == 422
    assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [good] * 501}).status_code == 422
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'backup') WHERE id=%s", (device["id"],))
    assert bridge.post("/bridge/backup-catalogue", json={"snapshots": [good]}).status_code == 403


def test_retention_preview_preserves_pins_and_latest_without_deleting():
    owner, _ = account()
    outsider, _ = account()
    device, bridge = paired(owner, "Retention")
    rows = report(bridge, 90)
    path = f"/api/backups/{device['id']}"
    owner.post(path + f"/snapshots/{rows[-1]['snapshot_id']}/mark", json={"pinned": True})
    small = owner.get(path + "/retention-preview?days=14&weeks=0&months=0").json()
    big = owner.get(path + "/retention-preview?days=60&weeks=0&months=0").json()
    assert small["kept"] == 15 and small["pinned"] == 1
    assert big["kept"] > small["kept"]
    assert small["read_only"] and small["reclaimable_bytes"] is None
    assert all(r["snapshot_id"] not in (rows[0]["snapshot_id"],rows[-1]["snapshot_id"]) for r in small["candidates"])
    assert owner.get("/api/backups/catalogue").json()["total"] == 90
    assert outsider.get(path + "/retention-preview").status_code == 404


def test_legacy_usage_is_owner_scoped_bounded_and_never_guessed(rest):
    import json
    owner, _ = account()
    outsider, _ = account()
    device, _ = paired(owner, "Storage")

    def storage(method, path, body):
        if method == "HEAD":
            return 200, {}, b"x" * 100
        return 200, {}, json.dumps([{"name": "a" * 64, "size": 200}]).encode()
    rest.answer = storage
    path = f"/api/backups/{device['id']}/usage"
    assert outsider.get(path).status_code == 404 and rest.calls == []
    result = owner.get(path)
    assert result.status_code == 200 and result.json()["stored_bytes"] == 1100
    assert len(rest.calls) == 6
    rest.answer = lambda method, path, body: (500, {}, b"private internal backend details")
    error = owner.get(path)
    assert error.status_code == 503 and "private" not in error.text


def test_recovery_history_requires_the_granted_target_and_actual_run():
    owner, _ = account()
    source, source_bridge = paired(owner, "Source")
    target, bridge = paired(owner, "Target")
    other, wrong = paired(owner, "Other target")
    grant = owner.post(f"/api/backups/{source['id']}/recovery", json={"target_device": target["id"]}).json()
    path = f"/bridge/backup-recovery/{grant['id']}/status"
    run = {"run": str(uuid4()), "operation": "restore", "state": "running"}
    assert wrong.post(path, json=run).status_code == 404
    assert bridge.post(path, json={**run,"state":"completed"}).status_code == 409
    assert bridge.post(path, json=run).status_code == 200
    assert source_bridge.post('/bridge/backup-status', json=run).status_code == 409
    assert bridge.post(path, json={**run,"state":"completed"}).status_code == 200
    assert bridge.post(path, json={**run,"state":"completed"}).status_code == 200
    history = owner.get('/api/backups/overview').json()["history"]
    assert len(history) == 1 and history[0]["device_name"] == 'Source' and history[0]["target_name"] == 'Target'
    assert history[0]["state"] == 'completed'
    assert bridge.post(path,json={**run,"operation":"backup"}).status_code == 422
    owner.delete(f"/api/backups/recovery/{grant['id']}")
    assert bridge.post(path, json={**run,"run":str(uuid4())}).status_code == 404


def test_recovery_device_can_report_lost_source_catalogue_with_provenance():
    owner, _ = account()
    source, source_bridge = paired(owner, "Lost source")
    target, bridge = paired(owner, "Recovery target")
    other, wrong = paired(owner, "Other target")
    rows = report(source_bridge, 2)
    with connection() as db:
        db.execute('DELETE FROM backup_snapshots WHERE device_id=%s',(source['id'],))
    grant = owner.post(f"/api/backups/{source['id']}/recovery",json={"target_device":target['id']}).json()
    path=f"/bridge/backup-recovery/{grant['id']}/catalogue"
    assert wrong.post(path,json={"snapshots":rows}).status_code==404
    assert bridge.post(path,json={"snapshots":rows}).status_code==200
    items=owner.get('/api/backups/catalogue').json()['items']
    assert len(items)==2 and all(row['device_name']=='Lost source' and row['reporter_name']=='Recovery target' for row in items)
    status=f"/bridge/backup-recovery/{grant['id']}/status"
    run=dict(run=str(uuid4()),operation='check',state='running',full_check=True)
    assert bridge.post(status,json=run).status_code==200
    assert bridge.post(status,json={**run,'phase':'verify'}).status_code==200
    assert bridge.post(status,json={**run,'state':'completed'}).status_code==200
    devices={row['id']:row for row in owner.get('/api/backups/overview').json()['devices']}
    assert devices[source['id']]['last_check'] is not None
    assert devices[target['id']]['last_check'] is None
    assert all(row['checked_at'] for row in owner.get('/api/backups/catalogue').json()['items'])
    owner.delete('/api/backups/recovery/'+grant['id'])
    assert bridge.post(path,json={"snapshots":rows}).status_code==404


def test_backup_metadata_does_not_block_authorized_device_purge(isolated_database):
    owner, _ = account()
    device, bridge = paired(owner, "Disposable metadata")
    report(bridge, 2)
    run={"run":str(uuid4()),"operation":"backup","state":"running"}
    assert bridge.post('/bridge/backup-status',json=run).status_code==200
    with connection() as db:
        db.execute('DELETE FROM devices WHERE id=%s',(device['id'],))
        assert db.execute('SELECT count(*) AS n FROM backup_snapshots').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM backup_activity').fetchone()['n']==0


def test_usage_measurement_capacity_is_bounded_and_recovers(rest):
    owner, _ = account()
    device, _ = paired(owner, "Capacity")
    path = f"/api/backups/{device['id']}/usage"
    owner.get(path)  # Start the native owner before blocking its storage backend.
    release, waiting = threading.Event(), threading.Semaphore(0)

    def slow(method, path, body):
        waiting.release()
        release.wait(10)
        return 404, {}, b""
    rest.answer = slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = [pool.submit(owner.get, path) for _ in range(2)]
        assert waiting.acquire(timeout=5) and waiting.acquire(timeout=5)
        assert owner.get(path).status_code == 503
        release.set()
        assert [r.result().status_code for r in running] == [200, 200]
    assert owner.get(path).json()["stored_bytes"] == 0
