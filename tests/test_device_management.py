from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account


def test_delegation_is_scoped_and_rechecked_at_execution(isolated_database):
    owner, _ = account()
    delegate, _ = account()
    stranger, _ = account()
    email = delegate.get("/api/me").json()["user"]["email"]
    device = owner.post("/api/devices", json=dict(name="Managed", capabilities=["desktop", "manage"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    payload = dict(request_id=str(uuid4()), devices=[device["id"]], operation="services")
    assert delegate.post("/api/device-management", json=payload).status_code == 403
    path = "/api/devices/" + device["id"] + "/managers"
    grant = owner.put(path, json=dict(email=email, operations=["services"])).json()
    assert delegate.get("/api/managed-devices").json()[0]["operations"] == ["services"]
    assert stranger.get("/api/managed-devices").json() == []
    response = delegate.post("/api/device-management", json=payload)
    assert response.status_code == 200, response.text
    action = response.json()["actions"][0]
    assert delegate.post("/api/device-management", json=payload).json()["actions"][0]["id"] == action["id"]
    assert (
        delegate.post("/api/device-management", json={**payload, "operation": "restart-watch"}).status_code
        == 409
    )
    assert (
        delegate.post(
            "/api/device-management",
            json={**payload, "request_id": str(uuid4()), "operation": "restart-watch"},
        ).status_code
        == 403
    )
    assert stranger.get("/api/device-management/" + payload["request_id"]).status_code == 404
    route = "/bridge/actions/" + action["id"]
    assert native.post(route, json=dict(state="claimed", revision=1)).status_code == 200
    owner.delete(path + "/" + grant["id"])
    assert native.get(route).status_code == 403
    assert (
        native.post(
            route, json=dict(state="completed", revision=2, result=dict(operation="services"))
        ).status_code
        == 403
    )
    assert delegate.get("/api/device-management/" + payload["request_id"]).status_code == 403
    payload["request_id"] = str(uuid4())
    result = owner.post("/api/device-management", json=payload).json()
    route = "/bridge/actions/" + result["actions"][0]["id"]
    assert native.post(route, json=dict(state="claimed", revision=1)).status_code == 200
    body = dict(
        state="completed",
        revision=2,
        result=dict(operation="services", services={"lumen-watch.service": "active"}),
    )
    assert native.post(route, json=body).status_code == 200
    assert native.post(route, json=body).json()["replayed"]
    assert (
        owner.post("/api/device-management", json={**payload, "operation": "update-apply"}).status_code == 422
    )
    assert owner.post("/api/device-management", json={**payload, "operation": "shell"}).status_code == 422


def test_schedules_have_durable_receipts_and_pause_on_revoked_rights(isolated_database):
    from datetime import datetime, timedelta, timezone
    from database import connection
    from native_worker import device_tick as tick

    owner, _ = account()
    other, _ = account()
    device = owner.post(
        "/api/devices", json=dict(name="Scheduled", capabilities=["desktop", "manage"])
    ).json()
    path = "/api/device-schedules/" + str(uuid4())
    payload = dict(
        name="Daily service check",
        request=dict(request_id=str(uuid4()), devices=[device["id"]], operation="services"),
        first_run=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        interval_minutes=1440,
    )
    result = owner.put(path, json=payload)
    assert result.status_code == 200, result.text
    assert other.put(path, json=payload).status_code == 404
    assert other.get("/api/device-schedules").json() == []
    with connection() as db:
        db.execute(
            "UPDATE device_schedules SET next_run=now()-interval '1 minute' WHERE id=%s",
            (result.json()["id"],),
        )
    tick()
    tick()
    row = owner.get("/api/device-schedules").json()[0]
    actions = owner.get("/api/device-management/" + row["last_request"]).json()["actions"]
    assert len(actions) == 1
    # Simulate a lost schedule commit after the management receipt was committed.
    with connection() as db:
        a = db.execute(
            "SELECT count(*) AS n FROM desktop_actions WHERE device_id=%s", (device["id"],)
        ).fetchone()["n"]
    assert a == 1
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["desktop"]})
    with connection() as db:
        db.execute("UPDATE device_schedules SET next_run=now()-interval '1 minute' WHERE id=%s", (row["id"],))
    tick()
    paused = owner.get("/api/device-schedules").json()[0]
    assert not paused["enabled"] and paused["last_error"]
    owner.delete(path)
    assert owner.get("/api/device-schedules").json() == []


def test_read_profile_can_check_but_cannot_change_devices(isolated_database):
    owner, _ = account()
    device = owner.post(
        "/api/devices", json={"name": "Read only", "capabilities": ["desktop", "system_read"]}
    ).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    listed = owner.get("/api/managed-devices").json()
    assert set(listed[0]["operations"]) == {"services", "update-check"}
    for operation in ("services", "update-check", "restart-watch", "restart-jobs"):
        response = owner.post(
            "/api/device-management",
            json={"request_id": str(uuid4()), "devices": [device["id"]], "operation": operation},
        )
        assert response.status_code == (200 if operation in ("services", "update-check") else 403)
        if response.status_code == 200:
            row = response.json()["actions"][0]
            assert native.get("/bridge/actions/" + row["id"]).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["desktop"]})
    assert native.get("/bridge/actions/" + row["id"]).status_code == 403


def test_service_progress_is_scoped_monotonic_and_requires_complete_results():
    owner, _ = account()
    other, _ = account()
    device = owner.post('/api/devices', json={'name':'Progress', 'capabilities':['desktop','system_read']}).json()
    wrong = other.post('/api/devices', json={'name':'Other', 'capabilities':['desktop','system_read']}).json()
    native = TestClient(app, headers={'Authorization':'Bearer '+device['token']})
    outsider = TestClient(app, headers={'Authorization':'Bearer '+wrong['token']})
    batch = owner.post('/api/device-management', json={'request_id':str(uuid4()),'devices':[device['id']],'operation':'services'}).json()
    identity = batch['actions'][0]['id']
    route = '/bridge/actions/'+identity
    names = ['lumen-server-connector.service','lumen-watch.service','lumen-jobs.service']
    payload = {'revision':2,'checks':{},'current':names[0]}
    assert native.post(route+'/progress',json=payload).status_code == 409
    assert native.post(route,json={'revision':1,'state':'claimed'}).status_code == 200
    assert outsider.post(route+'/progress',json=payload).status_code == 404
    assert native.post(route+'/progress',json=payload).status_code == 200
    assert native.post(route+'/progress',json={**payload,'current':'private.service'}).status_code == 422
    check = {'state':'active','load':'loaded','expected':'running'}
    payload['checks'][names[0]]=check
    payload['current']=names[1]
    assert native.post(route+'/progress',json=payload).status_code == 200
    assert native.post(route+'/progress',json=payload).status_code == 200
    assert native.post(route+'/progress',json={'revision':2,'checks':{},'current':names[0]}).status_code == 409
    partial={'state':'completed','revision':2,'result':{'operation':'services','services':{names[0]:'active'}}}
    assert native.post(route,json=partial).status_code == 409
    for i in (1,2):
        payload['checks'][names[i]]={**check, 'expected':'on-demand'}
        payload['current']=names[i+1] if i<2 else None
        assert native.post(route+'/progress',json=payload).status_code == 200
    final={**partial,'result':{'operation':'services','services':dict.fromkeys(names,'active')}}
    assert native.post(route,json=final).status_code == 200
    assert native.post(route,json=final).json()['replayed']
    assert native.post(route+'/progress',json=payload).status_code == 409
    assert len(owner.get('/api/desktop-actions/'+identity).json()['progress']['checks']) == 3
    owner.put('/api/devices/'+device['id']+'/permissions',json={'capabilities':[]})
    assert native.post(route+'/progress',json=payload).status_code == 403


def test_a_schedule_of_devices_may_start_every_minute_and_not_less_nor_beyond_a_year(isolated_database):
    from datetime import datetime, timedelta, timezone

    owner, _ = account()
    device = owner.post("/api/devices", json=dict(name="Minutely", capabilities=["desktop", "manage"])).json()

    def save(minutes):
        return owner.put("/api/device-schedules/" + str(uuid4()), json=dict(
            name="Often", request=dict(request_id=str(uuid4()), devices=[device["id"]], operation="services"),
            first_run=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), interval_minutes=minutes))

    for minutes in (1, 2, 14, 15, 525600):
        result = save(minutes)
        assert result.status_code == 200 and result.json()["interval_minutes"] == minutes, (minutes, result.text)
    for minutes in (0, -1, 525601):
        assert save(minutes).status_code == 422, minutes
