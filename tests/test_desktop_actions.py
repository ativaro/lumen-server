from concurrent.futures import ThreadPoolExecutor
from rust_tool_fixture import native_artifact_route as native_artifact_route
from test_rust_api import rust_server as rust_server

from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account
from server.data_ownership import DataOwner


def test_dismiss_unsuccessful_attempts_preserves_receipts_and_owner_boundary():
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Dismiss test", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    for state, expired, allowed in [
        ("failed", False, True), ("declined", False, True),
        ("pending", True, True), ("claimed", True, True),
        ("pending", False, False), ("claimed", False, False),
        ("completed", False, False), ("completed", True, False),
    ]:
        identity = str(uuid4())
        with connection() as db:
            db.execute(
                "INSERT INTO desktop_actions(id,user_id,device_id,app,state,expires) VALUES(%s,%s,%s,'companion',%s,now() + %s * interval '1 hour')",
                (identity, user["id"], device["id"], state, -1 if expired else 1),
            )
        path = "/api/desktop-actions/" + identity
        assert other.post(path + "/dismiss").status_code == 404
        assert native.post(path + "/dismiss").status_code == 403
        assert owner.post(path + "/dismiss").status_code == (200 if allowed else 409)
        if allowed:
            assert owner.post(path + "/dismiss").status_code == 200
        for query in ("", "?device_id=" + device["id"]):
            visible = {a["id"] for a in owner.get("/api/desktop-actions" + query).json()}
            assert (identity not in visible) == allowed
        assert owner.get(path).json()["state"] == state
        with connection() as db:
            assert db.execute("SELECT state FROM desktop_actions WHERE id=%s", (identity,)).fetchone()["state"] == state
    assert owner.post("/api/desktop-actions/" + str(uuid4()) + "/dismiss").status_code == 404


def test_one_file_target_expiry_claim_and_revocation(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Desktop"}).json()
    second = owner.post("/api/devices", json={"name": "Other desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    wrong = TestClient(app, headers={"Authorization": "Bearer " + second["token"]})
    file = owner.post(
        "/api/files",
        files={"file": ("result.txt", b"Synthetic artifact", "text/plain")},
    ).json()
    url = "/api/devices/" + device["id"] + "/open-artifact"
    assert other.post(url, json={"file_id": file["id"]}).status_code == 404
    created = owner.post(url, json={"file_id": file["id"]})
    assert created.status_code == 200
    action = created.json()
    path = "/bridge/actions/" + action["id"]
    assert wrong.get(path).status_code == 404
    preview = native.get(path).json()
    assert preview["name"] == "result.txt" and preview["revision"] == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: native.post(path, json={"revision": 1, "state": "claimed"}).json(), range(2))
        )
    assert sum(bool(r.get("replayed")) for r in results) == 1
    assert native.get("/bridge/artifacts/" + file["id"]).content == b"Synthetic artifact"
    assert native.post(path, json={"revision": 2, "state": "completed"}).status_code == 200
    assert native.post(path, json={"revision": 2, "state": "completed"}).json()["replayed"]
    assert native.post(path, json={"revision": 2, "state": "failed"}).status_code == 409
    expired = owner.post(url, json={"file_id": file["id"]}).json()
    with connection() as db:
        db.execute(
            "UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE id=%s", (expired["id"],)
        )
    assert native.get("/bridge/actions/" + expired["id"]).status_code == 410
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get(path).status_code == 403
    assert native.get("/bridge/artifacts/" + file["id"]).status_code == 403
    assert owner.post(url, json={"file_id": file["id"]}).status_code == 403
    assert native.get("/bridge/actions/" + str(uuid4())).status_code == 403


def test_native_app_requests_are_fixed_and_require_local_claim():
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Desktop", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    route = "/api/devices/" + device["id"] + "/launch"
    assert owner.post(route, json={"app": "/bin/sh"}).status_code == 422
    assert owner.post(route, json={"app": "companion"}).status_code == 422
    assert other.post(route, json={"app": "system"}).status_code == 403
    created = owner.post(route, json={"app": "system"})
    assert created.status_code == 200
    action = created.json()
    assert action["file_id"] is None
    pending = native.get("/bridge/actions").json()
    assert pending == [{"id": action["id"], "app": "system"}]
    path = "/bridge/actions/" + action["id"]
    assert native.get(path).json()["app"] == "system"
    assert native.post(path, json={"revision": 1, "state": "completed"}).status_code == 409
    claimed = native.post(path, json={"revision": 1, "state": "claimed"})
    assert claimed.status_code == 200
    assert native.post(path, json={"revision": 1, "state": "claimed"}).json()["replayed"]
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get(path).status_code == 403


def test_connection_receipts_are_revision_bound_and_capability_filtered():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Receipt desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    snapshot = native.get("/bridge/sync").json()
    assert "memory" in snapshot["capabilities"]
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 200
    )
    status = native.get("/bridge/connection").json()
    assert status["memory"]["memory_synced_at"] and status["memory"]["memory_synced_count"] == 0
    assert not any("token" in key for key in status)
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["memory"]})
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 409
    )
    limited = native.get("/bridge/connection").json()
    assert limited["tasks"] == [] and limited["backup"] is None
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 403
    )
    assert native.get("/bridge/connection").json()["memory"] is None
    owner.delete("/api/devices/" + device["id"])
    assert native.get("/bridge/connection").status_code == 401


def test_system_snapshot_is_explicit_bounded_and_device_scoped(isolated_database):
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Snapshot", "capabilities": ["desktop", "system_read"]}).json()
    second = owner.post("/api/devices", json={"name": "Other", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    wrong = TestClient(app, headers={"Authorization": "Bearer " + second["token"]})
    action = owner.post("/api/devices/" + device["id"] + "/launch", json={"app": "system_snapshot"}).json()
    route = "/bridge/actions/" + action["id"]
    result = {
        "measured": "2026-10-06T08:00:00Z",
        "cpu": 17.5,
        "cores": 8,
        "memory_total": 8 * 1024**3,
        "memory_used": 2 * 1024**3,
    }
    complete = {"state": "completed", "revision": 2, "result": result}
    assert wrong.get(route).status_code == 404
    assert other.get("/api/desktop-actions/" + action["id"]).status_code == 404
    assert native.post(route, json=complete).status_code == 409
    assert native.post(route, json={"state": "claimed", "revision": 1, "result": result}).status_code == 400
    assert native.post(route, json={"state": "claimed", "revision": 1}).status_code == 200
    assert native.post(route, json={**complete, "result": {**result, "cpu": 101}}).status_code == 422
    assert (
        native.post(route, json={**complete, "result": {**result, "processes": ["private"]}}).status_code
        == 422
    )
    assert native.post(route, json={"state": "completed", "revision": 2}).status_code == 400
    assert native.post(route, json=complete).status_code == 200
    assert native.post(route, json=complete).json()["replayed"]
    assert native.post(route, json={**complete, "result": {**result, "cpu": 22}}).status_code == 409
    stored = owner.get("/api/desktop-actions/" + action["id"]).json()
    assert stored["result"]["cpu"] == 17.5
    from server import mcp
    from server.devices import token_user
    from fastapi import HTTPException
    import pytest

    marker = mcp.caller.set(token_user(second["token"]))
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_desktop_request_status(action["id"])
        assert denied.value.status_code == 404
    finally:
        mcp.caller.reset(marker)
    pending = owner.post("/api/devices/" + device["id"] + "/launch", json={"app": "system_snapshot"}).json()
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert (
        native.post("/bridge/actions/" + pending["id"], json={"state": "claimed", "revision": 1}).status_code
        == 403
    )


import asyncio
from threading import Event
from uuid import UUID
import psycopg
import pytest
from fastapi import HTTPException
from starlette.requests import Request
from server import desktop_actions, devices, files
from test_desktop_compose_pause import wait_blocked
from test_result_artifact_consumers import native_files as native_files, wait_expired
from test_desktop_compose_artifact_reads import published as published
from test_desktop_app_tasks import environment as environment


@pytest.fixture
def userfile_bridge(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    device = owner.post('/api/devices', json={'name': 'Lumen one-file reader',
                        'capabilities': ['desktop', 'artifacts']}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    actor = devices.token_user(device['token'])
    assert set(actor['capabilities']) == {'desktop', 'artifacts'}
    payload = b'Native action userfile\n' * 24000
    file = owner.post('/api/files', files={'file': ('ordinary.txt', payload, 'text/plain')}).json()
    action = owner.post('/api/devices/' + device['id'] + '/open-artifact', json={'file_id': file['id']})
    action.raise_for_status()
    action = action.json()
    native.post('/bridge/actions/' + action['id'], json={'revision': 1, 'state': 'claimed'}).raise_for_status()
    yield dict(owner=owner, user=user, device=device, native=native, actor=actor,
               file=file, action=action, payload=payload, path='/bridge/artifacts/' + file['id'])
    native.close()


def _userfile_bridge_loss(case, loss):
    with connection() as db:
        if loss in ('desktop', 'artifacts'):
            db.execute('UPDATE devices SET capabilities=%s WHERE id=%s',
                       (['artifacts'] if loss == 'desktop' else ['desktop'], case['device']['id']))
        elif loss == 'revoked': db.execute('UPDATE devices SET revoked=true WHERE id=%s', (case['device']['id'],))
        elif loss == 'kind': db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (case['device']['id'],))
        elif loss == 'user': db.execute('UPDATE users SET active=false WHERE id=%s', (case['user']['id'],))
        elif loss == 'foreign_owner':
            other=uuid4()
            db.execute("INSERT INTO users(id,email,name,password_hash) VALUES(%s,%s,'Other synthetic account','unused')", (other,str(other)+'@test.invalid'))
            db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (DataOwner(other),case['file']['id']))
        elif loss == 'project_owner':
            project=uuid4()
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Synthetic project')", (project,case['user']['id']))
            db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (DataOwner(case['user']['id'],project),case['file']['id']))
        elif loss == 'trash': db.execute('UPDATE files SET trashed=true WHERE id=%s', (case['file']['id'],))
        elif loss == 'purpose': db.execute("UPDATE files SET purpose='context' WHERE id=%s", (case['file']['id'],))
        elif loss == 'hash': db.execute("UPDATE files SET sha256=%s WHERE id=%s", ('0'*64, case['file']['id']))
        elif loss == 'object': db.execute("UPDATE files SET storage_key='changed-object' WHERE id=%s", (case['file']['id'],))
        elif loss == 'file_revision': db.execute('UPDATE files SET revision=revision+1 WHERE id=%s', (case['file']['id'],))
        elif loss == 'revision': db.execute('UPDATE desktop_actions SET revision=revision+1 WHERE id=%s', (case['action']['id'],))
        elif loss == 'dismissed': db.execute('UPDATE desktop_actions SET dismissed=true WHERE id=%s', (case['action']['id'],))
        elif loss == 'app': db.execute("UPDATE desktop_actions SET app='system',file_id=NULL WHERE id=%s", (case['action']['id'],))
        elif loss == 'deleted': db.execute('DELETE FROM desktop_actions WHERE id=%s', (case['action']['id'],))
        elif loss == 'expired': db.execute("UPDATE desktop_actions SET expires=clock_timestamp()-interval '1 second' WHERE id=%s", (case['action']['id'],))
        elif loss in ('pending', 'completed', 'failed', 'declined'):
            db.execute('UPDATE desktop_actions SET state=%s WHERE id=%s', (loss, case['action']['id']))
        elif loss == 'replacement':
            db.execute("UPDATE desktop_actions SET state='completed',revision=revision+1 WHERE id=%s", (case['action']['id'],))
            db.execute("INSERT INTO desktop_actions(id,user_id,device_id,file_id,state,revision) VALUES(%s,%s,%s,%s,'claimed',2)",
                       (uuid4(), case['user']['id'], case['device']['id'], case['file']['id']))
        else: raise AssertionError(loss)


def test_userfile_bridge_dual_grant_range_and_immutable_version(userfile_bridge):
    c = userfile_bridge
    assert c['native'].get(c['path']).content == c['payload']
    response = c['native'].get(c['path'], headers={'Range': 'bytes=7-31'})
    assert response.status_code == 206 and response.content == c['payload'][7:32]
    assert response.headers['content-range'] == f"bytes 7-31/{len(c['payload'])}"
    assert response.headers['cache-control'] == 'no-store' and response.headers['accept-ranges'] == 'bytes'
    assert c['native'].get(c['path'], headers={'Range': 'bytes=7-31', 'If-Range': response.headers['etag']}).content == c['payload'][7:32]
    assert c['native'].get(c['path'], headers={'Range': 'bytes=7-31', 'If-Range': '"different"'}).content == c['payload']
    newer = c['owner'].post('/api/files', data={'replaces': c['file']['id']},
                            files={'file': ('ordinary.txt', b'New immutable version', 'text/plain')})
    newer.raise_for_status()
    assert newer.json()['id'] != c['file']['id']
    assert c['native'].get(c['path']).content == c['payload']
    assert c['native'].get('/bridge/artifacts/' + newer.json()['id']).status_code == 404


@pytest.mark.parametrize('loss', ['desktop','artifacts','revoked','kind','user','foreign_owner','project_owner','trash',
                                  'purpose','pending','completed','failed','declined','expired','dismissed','app','deleted'])
def test_userfile_bridge_actual_revocation_and_action_boundaries(userfile_bridge, loss):
    c = userfile_bridge
    assert c['native'].get(c['path']).content == c['payload']
    _userfile_bridge_loss(c, loss)
    assert c['native'].get(c['path']).status_code in (401,403,404,409,410)


def test_userfile_bridge_foreign_owner_device_and_file_cannot_use_action(userfile_bridge):
    c = userfile_bridge
    device = c['owner'].post('/api/devices', json={'name': 'Lumen second reader', 'capabilities': ['desktop','artifacts']}).json()
    other, _ = account()
    foreign = other.post('/api/devices', json={'name': 'Lumen foreign reader', 'capabilities': ['desktop','artifacts']}).json()
    for record in (device, foreign):
        client = TestClient(app, headers={'Authorization': 'Bearer ' + record['token']})
        try:
            assert client.get(c['path']).status_code == 404
        finally:
            client.close()
    unrelated = c['owner'].post('/api/files', files={'file': ('another.txt', b'Not granted', 'text/plain')}).json()
    assert c['native'].get('/bridge/artifacts/' + unrelated['id']).status_code == 404
    assert c['native'].get(c['path']).content == c['payload']


def test_userfile_bridge_stale_real_native_requires_current_desktop(userfile_bridge):
    c = userfile_bridge
    _userfile_bridge_loss(c, 'desktop')
    with connection(c['user']['id']) as db:
        with pytest.raises(HTTPException) as error:
            desktop_actions._file_action_reader(db, UUID(c['file']['id']), c['actor'])
        assert error.value.status_code == 403


def test_userfile_bridge_task_provenance_cannot_be_downgraded(native_files):
    env, task, identity, _, device, actor, native, _ = native_files
    action = env[0].post('/api/devices/' + device['id'] + '/open-artifact', json={'file_id': str(identity)}).json()
    native.post('/bridge/actions/' + action['id'], json={'revision': 1, 'state': 'claimed'}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE files SET purpose='user' WHERE id=%s", (identity,))
        db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (task['id'],))
    assert native.get('/bridge/artifacts/' + str(identity)).status_code in (403,409)


def test_userfile_bridge_same_actor_transaction_for_every_stream_check(userfile_bridge, monkeypatch):
    c = userfile_bridge
    original, original_reader = psycopg.Connection.execute, desktop_actions._file_action_reader
    reads, actions, rounds = [], [], []
    def state(db):
        return original(db, "SELECT pg_backend_pid() pid,txid_current() tx,current_role role,lumen_uid()::text actor,"
                            "current_setting('lumen.user_id',true) guc").fetchone()
    def execute(db, query, *args, **kw):
        text = query if isinstance(query, str) else query.as_string(db)
        if 'FROM files WHERE id=' in text: reads.append(state(db))
        if 'FROM desktop_actions a WHERE' in text: actions.append(state(db))
        return original(db, query, *args, **kw)
    def reader(db, *args, **kw):
        before = state(db); start = len(reads), len(actions)
        result = original_reader(db, *args, **kw)
        assert state(db) == before
        rows = reads[start[0]:] + actions[start[1]:]
        assert rows and all((x['pid'],x['tx'],x['actor'],x['guc']) ==
                            (before['pid'],before['tx'],before['actor'],before['guc']) for x in rows)
        assert all(x['role']=='lumen_app' for x in reads[start[0]:])
        rounds.append(before)
        return result
    monkeypatch.setattr(psycopg.Connection, 'execute', execute)
    monkeypatch.setattr(desktop_actions, '_file_action_reader', reader)
    assert c['native'].get(c['path']).content == c['payload']
    assert len(rounds) >= 4 and len({x['tx'] for x in rounds}) == len(rounds)
    assert all(x['actor'] == str(c['user']['id']) and x['role']=='lumen_app' for x in rounds)


@pytest.mark.parametrize('stage', ['device','action'])
def test_userfile_bridge_savepoint_sql_error_restores_actor(userfile_bridge, monkeypatch, stage):
    c = userfile_bridge; original = psycopg.Connection.execute
    def execute(db, query, *args, **kw):
        if isinstance(query, str) and (('SELECT d.id FROM devices d JOIN users' in query) if stage=='device'
                                      else ('FROM desktop_actions a WHERE' in query)):
            return original(db, 'SELECT * FROM nonexistent_userfile_bridge_fixture')
        return original(db, query, *args, **kw)
    monkeypatch.setattr(psycopg.Connection, 'execute', execute)
    with connection(c['user']['id']) as db:
        sql = "SELECT txid_current() tx,current_role role,lumen_uid()::text actor,current_setting('lumen.user_id',true) guc"
        before = db.execute(sql).fetchone()
        with pytest.raises(psycopg.errors.UndefinedTable):
            desktop_actions._file_action_reader(db, UUID(c['file']['id']), c['actor'])
        assert db.execute(sql).fetchone() == before
        assert db.execute('SELECT id FROM files WHERE id=%s', (c['file']['id'],)).fetchone()


def test_userfile_bridge_actual_action_wait_expiry_and_device_order(userfile_bridge):
    c = userfile_bridge
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            expiry = blocker.execute("UPDATE desktop_actions SET expires=clock_timestamp()+interval '1 second' WHERE id=%s RETURNING expires",
                                     (c['action']['id'],)).fetchone()['expires']
            attempt = pool.submit(c['native'].get, c['path'])
            wait_blocked(blocker.info.backend_pid, attempt)
            with connection() as db:
                waiting = db.execute('SELECT pid,query FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))',
                                     (blocker.info.backend_pid,)).fetchone()
            assert 'desktop_actions' in waiting['query']
            revoke = pool.submit(c['owner'].put, '/api/devices/' + c['device']['id'] + '/permissions',
                                 json={'capabilities': ['artifacts']})
            wait_blocked(waiting['pid'], revoke)
            wait_expired(expiry)
        response = attempt.result(timeout=8)
        revoke.result(timeout=8).raise_for_status()
    assert response.status_code == 410, response.text
    assert c['native'].get(c['path']).status_code == 403


@pytest.mark.parametrize('loss', ['desktop','artifacts','revoked','kind','user','foreign_owner','project_owner','trash','purpose',
                                  'revision','completed','replacement','hash','object','file_revision','ttl'])
def test_userfile_bridge_slow_real_read_rechecks_and_closes(userfile_bridge, monkeypatch, loss):
    c = userfile_bridge
    if loss == 'ttl':
        with connection() as db:
            expiry = db.execute("UPDATE desktop_actions SET expires=clock_timestamp()+interval '2 seconds' WHERE id=%s RETURNING expires",
                                (c['action']['id'],)).fetchone()['expires']
    started, release, closed = Event(), Event(), Event()
    opened = files.Objects.open
    class Slow:
        def __init__(self, source): self.source, self.reads = source, 0
        def seek(self, offset): return self.source.seek(offset)
        def read(self, size):
            data = self.source.read(size); self.reads += 1
            if self.reads == 2:
                started.set()
                assert release.wait(6), 'Real second read was not released'
            return data
        def close(self):
            self.source.close(); closed.set()
    def opening(store, *args, **kw): return Slow(opened(store, *args, **kw))
    monkeypatch.setattr(files.Objects, 'open', opening)
    response = devices.artifact(UUID(c['file']['id']), c['actor'], Request({'type':'http', 'headers':[(b'range',b'bytes=0-393215')]}))
    async def consume():
        iterator = response.body_iterator
        assert await anext(iterator) == c['payload'][:128*1024]
        pending = asyncio.create_task(anext(iterator))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            if loss == 'ttl': wait_expired(expiry)
            else: _userfile_bridge_loss(c, loss)
        finally:
            release.set()
        with pytest.raises(HTTPException): await pending
        await iterator.aclose()
    asyncio.run(consume())
    assert closed.is_set(), 'Source must close before the revoked read returns'


@pytest.mark.parametrize('wrong_actor', [False,True])
def test_userfile_bridge_refuses_owner_or_other_actor_cursor(userfile_bridge, wrong_actor):
    c = userfile_bridge
    other, other_user = account()
    with connection(other_user['id'] if wrong_actor else None) as db:
        sql = "SELECT current_role role,lumen_uid()::text actor,txid_current() tx,current_setting('lumen.user_id',true) guc"
        before = db.execute(sql).fetchone()
        with pytest.raises(HTTPException) as error:
            desktop_actions._file_action_reader(db, UUID(c['file']['id']), c['actor'])
        assert error.value.status_code == 403 and db.execute(sql).fetchone() == before
