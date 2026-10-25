from uuid import UUID, uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account


def test_native_history_receipts_scope_and_revocation():
    owner, user = account()
    other, stranger = account()
    device = owner.post("/api/devices", json={"name": "Conversation test"}).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    foreign_device = other.post("/api/devices", json={"name": "Foreign"}).json()
    foreign = TestClient(app, headers={"Authorization": "Bearer " + foreign_device["token"]})
    key = str(uuid4())
    assert client.get("/bridge/task-receipts/" + key).json() is None
    body = dict(prompt="Synthetic 日本語", idempotency_key=key)
    created = client.post("/bridge/tasks", json=body)
    assert created.status_code == 200, created.text
    task = created.json()
    identity = task["id"]
    assert client.post("/bridge/tasks", json=body).json()["id"] == identity
    assert client.get("/bridge/task-receipts/" + key).json()["id"] == identity
    assert foreign.get("/bridge/task-receipts/" + key).json() is None
    assert foreign.get("/bridge/tasks/" + identity + "/history").status_code == 404
    assert client.get("/bridge/conversations").json()["items"][0]["id"] == identity
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Answer' WHERE id=%s", (identity,))
    child = client.post(
        "/bridge/tasks", json={**body, "parent_id": identity, "idempotency_key": str(uuid4())}
    ).json()
    rows = client.get("/bridge/tasks/" + child["id"] + "/history").json()
    assert [row["id"] for row in rows] == [identity, child["id"]]
    assert rows[0]["result"] == "Answer"
    assert client.post("/bridge/tasks/" + child["id"] + "/cancel", json={}).json()["state"] == "cancelled"
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device["id"],))
    for path in [
        "/bridge/conversations",
        "/bridge/task-receipts/" + key,
        "/bridge/tasks/" + identity + "/history",
    ]:
        assert client.get(path).status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert client.get("/bridge/conversations").status_code == 401


def test_native_context_receipts_limits_and_model_scope(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json=dict(name="Native", capabilities=["tasks", "artifacts"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    path = "/bridge/context-files/" + str(uuid4())
    body = dict(name="notes.md", text="Selected content")
    result = native.post(path, json=body)
    assert result.status_code == 200, result.text
    file = result.json()
    assert native.post(path, json=body).json()["id"] == file["id"]
    assert native.post(path, json={**body, "text": "Different"}).status_code == 409
    assert (
        native.post(
            "/bridge/context-files/" + str(uuid4()), json=dict(name="../secret", text="No")
        ).status_code
        == 422
    )
    assert (
        native.post(
            "/bridge/context-files/" + str(uuid4()), json=dict(name="large", text="ä" * 40000)
        ).status_code
        == 413
    )
    monkeypatch.setattr("server.engine.models", lambda *args, **kwargs: [{"id": "synthetic/test", "name": "Test"}])
    payload = dict(
        prompt="Summarize",
        model="synthetic/test",
        idempotency_key=str(uuid4()),
        attachments=[dict(id=file["id"], kind="file", revision=1)],
    )
    task = native.post("/bridge/tasks", json=payload)
    assert task.status_code == 200, task.text
    assert task.json()["model"] == "synthetic/test"
    assert native.post("/bridge/tasks", json={**payload, "model": "foreign/unavailable"}).status_code == 400
    assert other.get("/api/files/" + file["id"] + "/content").status_code == 404
    owner.put("/api/devices/" + device["id"] + "/permissions", json=dict(capabilities=["tasks"]))
    assert native.post(path, json=body).status_code == 403


def test_native_approval_needs_separate_capability_and_exact_task(isolated_database):
    from test_proposals import proposal

    owner, user = account()
    other, _ = account()
    change = proposal(owner, user)
    device = owner.post("/api/devices", json=dict(name="Native", capabilities=["tasks"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task_id = str(change["task_id"])
    path = "/bridge/tasks/" + task_id + "/approvals/proposal/" + str(change["id"])
    assert native.post(path, json={"allow": True}).status_code == 403
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks", "approvals"]})
    preview = native.get("/bridge/tasks/" + task_id + "/approvals").json()
    assert preview[0]["body"] == change["body"]
    assert other.post("/api/proposals/" + str(change["id"]) + "/approve", json={}).status_code == 404
    assert native.post(path, json={"allow": True}).status_code == 200
    assert native.post(path, json={"allow": True}).status_code == 409
    assert native.get("/bridge/tasks/" + task_id + "/approvals").json() == []


import pytest
from test_desktop_app_tasks import environment, queued


@pytest.fixture
def native_receipt(environment):
    owner, user, *_ = environment
    task, _ = queued(environment)
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='completed',result='Receipt result 世界' WHERE id=%s RETURNING *", (task['id'],)).fetchone()
    reader = owner.post('/api/devices', json=dict(name='Lumen receipt reader', capabilities=['tasks'])).json()
    client = TestClient(app, headers={'Authorization':'Bearer '+reader['token']})
    yield dict(environment=environment, task=task, reader=reader, client=client,
               path='/bridge/task-receipts/'+task['idempotency_key'])
    client.close()


def _receipt_state(identity):
    with connection() as db:
        return dict(task=db.execute('SELECT to_jsonb(t) row FROM tasks t WHERE id=%s', (identity,)).fetchone(),
                    proof=db.execute('SELECT to_jsonb(p) row FROM desktop_app_tasks p WHERE task_id=%s', (identity,)).fetchone(),
                    outbox=db.execute('SELECT to_jsonb(o) row FROM outbox o WHERE task_id=%s', (identity,)).fetchall(),
                    events=db.execute("SELECT to_jsonb(e) row FROM events e WHERE payload->>'id'=%s ORDER BY id", (str(identity),)).fetchall())


def test_native_receipt_keeps_raw_dto_and_does_not_borrow_producer_session(native_receipt):
    from fastapi.encoders import jsonable_encoder
    from server.devices import token_user
    from server.jobs import public_task

    case=native_receipt; owner,user,producer,*_=case['environment']
    actor=token_user(case['reader']['token'])
    assert actor['capabilities']==['tasks'] and 'device_kind' not in actor and 'csrf' not in actor
    with connection(user['id']) as db:
        expected=jsonable_encoder(public_task(db.execute('SELECT * FROM tasks WHERE id=%s', (case['task']['id'],)).fetchone()))
    before=_receipt_state(case['task']['id'])
    response=case['client'].get(case['path'])
    assert response.status_code==200 and response.json()==expected
    assert _receipt_state(case['task']['id'])==before
    assert not {'can_control','can_write','routine_name'} & set(response.json())
    with connection() as db:
        db.execute('DELETE FROM sessions WHERE device_id=%s', (producer['id'],))
        db.execute('DELETE FROM desktop_app_logins WHERE device_id=%s', (producer['id'],))
    assert case['client'].get(case['path']).json()==expected
    assert _receipt_state(case['task']['id'])==before


@pytest.mark.parametrize('change', ['kind','proof_origin','proof_owner','proof_contract','private_storage'])
def test_native_receipt_rejects_changed_bound_provenance(native_receipt,change):
    case=native_receipt
    assert case['client'].get(case['path']).status_code==200
    with connection() as db:
        if change=='kind':db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (case['task']['id'],))
        elif change=='proof_origin':db.execute("UPDATE desktop_app_tasks SET origin='https://other.test.invalid' WHERE task_id=%s", (case['task']['id'],))
        elif change=='proof_owner':db.execute('UPDATE desktop_app_tasks SET user_id=%s WHERE task_id=%s', (uuid4(),case['task']['id']))
        elif change=='proof_contract':db.execute('UPDATE desktop_app_tasks SET contract_hash=%s WHERE task_id=%s', (b'x'*32,case['task']['id']))
        else:
            project = uuid4(); user = case['environment'][1]
            db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Changed receipt ownership')", (project,user['id']))
            db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (DataOwner(user['id'],project),case['task']['id']))
    before=_receipt_state(case['task']['id'])
    response=case['client'].get(case['path'])
    assert response.status_code==403,response.text
    assert _receipt_state(case['task']['id'])==before


def test_native_receipt_preserves_rls_unknown_keys_and_reader_role(native_receipt):
    from server.jobs import NewTask, submit
    from test_projects import collection
    case=native_receipt;owner,user,*_=case['environment']
    assert case['client'].get('/bridge/task-receipts/'+str(uuid4())).json() is None
    other,manager=account();device=other.post('/api/devices',json=dict(name='Foreign receipt',capabilities=['tasks'])).json()
    foreign=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    try:
        response=foreign.get(case['path'])
        assert response.status_code==200 and response.json() is None
    finally:
        foreign.close()
    project=collection(other);key=str(uuid4())
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project['id'],user['id']))
    task=submit(NewTask(data_owner=DataOwner(manager['id'],UUID(project['id'])),prompt='Readable project receipt',idempotency_key=key),{'id':user['id']})
    path='/bridge/task-receipts/'+key
    with connection() as db:db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (project['id'],user['id']))
    assert case['client'].get(path).json()['id']==str(task['id'])
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project['id'],user['id']))
    response=case['client'].get(path)
    assert response.status_code==200 and response.json() is None


def test_native_receipt_preserves_real_unbound_native_text_with_insert_receipt(native_receipt):
    from server.devices import token_user
    from server.jobs import TaskRequest,submit

    case=native_receipt;owner,_,producer,*_=case['environment']
    access='/api/devices/'+producer['id']+'/data-access'
    owner.put(access,json=dict(areas=['tasks','translate'],revision=owner.get(access).json()['revision'])).raise_for_status()
    actor=token_user(producer['token']);key=str(uuid4())
    task=submit(TaskRequest(prompt='Native unbound receipt',kind='text_transform',idempotency_key=key),actor)
    with connection() as db:
        assert db.execute('SELECT 1 FROM desktop_app_task_inserts WHERE task_id=%s', (task['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM desktop_app_tasks WHERE task_id=%s', (task['id'],)).fetchone()
    before=_receipt_state(task['id'])
    response=case['client'].get('/bridge/task-receipts/'+key)
    assert response.status_code==200 and response.json()['id']==str(task['id'])
    assert _receipt_state(task['id'])==before


def test_native_receipt_unknown_key_checks_actual_native_reader_kind(native_receipt):
    case=native_receipt;owner,user,producer,native,*_=case['environment']
    owner.put('/api/devices/'+producer['id']+'/permissions',json=dict(capabilities=['tasks'])).raise_for_status()
    path='/bridge/task-receipts/'+str(uuid4())
    assert native.get(path).json() is None
    with connection() as db:
        assert db.execute('SELECT 1 FROM sessions WHERE device_id=%s AND expires>now()', (producer['id'],)).fetchone()
        db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (producer['id'],))
    response=native.get(path)
    assert response.status_code==403,response.text


@pytest.mark.parametrize('change,expected', [('grant',403),('revoked',401)])
def test_native_receipt_checks_current_device_revocation(native_receipt,change,expected):
    case=native_receipt
    assert case['client'].get(case['path']).status_code==200
    with connection() as db:
        if change=='grant':db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (case['reader']['id'],))
        else:db.execute('UPDATE devices SET revoked=true WHERE id=%s', (case['reader']['id'],))
    for path in (case['path'],'/bridge/task-receipts/'+str(uuid4())):
        assert case['client'].get(path).status_code==expected


def _receipt_waiter(blocker,future):
    from time import monotonic
    from threading import Event

    end=monotonic()+4
    while monotonic()<end:
        with connection() as db:
            row=db.execute('SELECT pid,query,wait_event_type FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone()
        if row:return row
        if future.done():return None
        Event().wait(.01)
    raise AssertionError('Receipt/revoker neither completed nor reached an actual PostgreSQL wait')


def test_native_receipt_locks_device_before_task_and_materializes_after_wait(native_receipt):
    from concurrent.futures import ThreadPoolExecutor

    case=native_receipt;owner,*_=case['environment'];revoker=None
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as holder:
            pid=holder.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
            holder.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (case['task']['id'],)).fetchone()
            holder.execute("UPDATE tasks SET result='Fresh protected receipt payload' WHERE id=%s", (case['task']['id'],))
            reader=pool.submit(case['client'].get,case['path'])
            try:
                wait=_receipt_waiter(pid,reader)
                if wait:
                    assert wait['wait_event_type']=='Lock' and 'lumen_lock_desktop_task_result' in wait['query']
                    revoker=pool.submit(owner.put,'/api/devices/'+case['reader']['id']+'/permissions',json=dict(capabilities=[]))
                    revoked_wait=_receipt_waiter(wait['pid'],revoker)
                    assert revoked_wait and revoked_wait['wait_event_type']=='Lock' and 'devices' in revoked_wait['query']
            finally:
                holder.commit()
        response=reader.result(timeout=6)
        if revoker:revoker.result(timeout=6).raise_for_status()
    print({'task_wait':bool(wait),'device_revoke_wait':bool(revoker),'receipt_status':response.status_code})
    assert wait is not None,'Receipt returned before the held task row without the result-reader fence'
    assert response.status_code==200 and response.json()['result']=='Fresh protected receipt payload'
    assert case['client'].get(case['path']).status_code==403


def test_native_receipt_rejects_provenance_changed_during_task_row_wait(native_receipt):
    from concurrent.futures import ThreadPoolExecutor

    case=native_receipt
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            pid=holder.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
            holder.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (case['task']['id'],)).fetchone()
            holder.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (case['task']['id'],))
            reader=pool.submit(case['client'].get,case['path'])
            try:wait=_receipt_waiter(pid,reader)
            finally:holder.commit()
        response=reader.result(timeout=6)
    assert wait is not None,'Receipt returned without waiting for the actual task row'
    assert response.status_code==403,response.text


def test_native_receipt_rechecks_after_actual_dto_materialization(native_receipt,monkeypatch):
    from server import devices

    case=native_receipt;original=devices.public_task
    assert case['client'].get(case['path']).status_code==200
    def materialize(row):
        payload=original(row)
        monkeypatch.setenv('LUMEN_ORIGIN','https://changed-after-payload.test.invalid')
        return payload
    monkeypatch.setattr(devices,'public_task',materialize)
    response=case['client'].get(case['path'])
    assert response.status_code==403,response.text
