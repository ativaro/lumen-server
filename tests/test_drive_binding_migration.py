"""Real RLS and transactional coverage for old desktop binding conversion."""

import hashlib
import pytest
from uuid import uuid4, UUID, uuid5
from psycopg.types.json import Jsonb
from server.data_ownership import DataOwner
from server import drive_uploads
from test_auth import account
from test_project_sync import paired
from server.db import connection
from test_drive_uploads import stage as upload_stage

BASE = "/bridge/drive/migrations"


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "objects"))
    owner, user = account()
    user['legacy_target']=uuid4()  # Saved binding provenance; never the current owner.
    client, device = paired(owner, ["drive"])
    file = ok(
        client.post(
            "/bridge/drive/upload",
            data=dict(request_id=str(uuid4()), sha256=hashlib.sha256(b"original").hexdigest()),
            files={"file": ("original.txt", b"original", "text/plain")},
        )
    )
    return owner, user, client, device, file


def plan(user, file, **extra):
    return dict(
        binding_fingerprint="a" * 64,
        legacy_target=str(user["legacy_target"]),
        folder=str(uuid4()),
        new_name="Converted",
        files=[file["id"]],
        folders=[],
        uploads=[],
        **extra,
    )


def preview(client, body):
    return ok(client.post(BASE + "/preview", json=body))


def apply(client, body, view, identity=None):
    return client.post(
        BASE + "/" + (identity or str(uuid4())), json=dict(plan=body, fingerprint=view["fingerprint"])
    )


def upload_body(user, payload=b"queued", **extra):
    return dict(
        workspace=str(user["legacy_target"]),
        name="queued.txt",
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        **extra,
    )


def historical_stage(user, device, request, body, payload=b"queued", received=0):
    """Persist one original pre-cut contract; a retired normal POST is never intercepted."""
    device=UUID(device['id'] if isinstance(device,dict) else str(device))
    request=UUID(str(request));legacy=UUID(body['workspace'])
    model=drive_uploads.Upload.model_validate(body)
    assert model.size==len(payload) and model.sha256==hashlib.sha256(payload).hexdigest()
    metadata=dict(model.model_dump(mode='json'),request_id=str(request))
    identity=uuid5(device,str(legacy)+':'+str(request))
    with connection() as db:
        db.execute("""INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,metadata)
            VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (identity,user['id'],device,user['data_owner'],len(payload),received,Jsonb(metadata)))
    upload_stage(identity).write_bytes(payload[:received])
    return dict(id=str(identity),offset=received,size=len(payload),completed=False)


def historical_file(user, device, request, name, payload):
    import io,json
    from server.storage import Objects,target
    from server.files import public_file
    from fastapi.encoders import jsonable_encoder
    identity=uuid5(UUID(device['id']),str(user['legacy_target'])+':'+str(request))
    checksum=hashlib.sha256(payload).hexdigest()
    fingerprint=hashlib.sha256(json.dumps([str(user['legacy_target']),name,str(None),str(None),None,checksum]).encode()).hexdigest()
    destination=target();Objects(destination).put(str(identity),io.BytesIO(payload))
    with connection() as db:
        row=db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,storage_key,upload_fingerprint)
            VALUES(%s,%s,%s,%s,'text/plain',%s,%s,%s,%s,%s,%s) RETURNING *""",
            (identity,user['data_owner'],user['id'],name,len(payload),checksum,identity,destination['id'],str(identity),fingerprint)).fetchone()
    return jsonable_encoder(public_file(row))

def resume(client, body, view, identity):
    return ok(client.post(BASE+'/uploads/'+str(identity)+'/resume',
        json=dict(plan=body,fingerprint=view['fingerprint'])))

def test_move_receipt_cancel_rights_and_revisions(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    folder = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Nested")))
    nested = ok(
        client.post(
            "/bridge/drive/upload",
            data=dict(
                folder=folder["id"], request_id=str(uuid4()), sha256=hashlib.sha256(b"nested").hexdigest()
            ),
            files={"file": ("nested.txt", b"nested", "text/plain")},
        )
    )
    body = plan(user, file)
    body["folders"] = [folder["id"]]
    view = preview(client, body)
    assert len(view["files"]) == 2
    identity = str(uuid4())
    result = ok(apply(client, body, view, identity))
    assert ok(apply(client, body, view, identity)) == result
    assert ok(client.get(BASE + "/" + identity)) == result
    assert ok(client.delete(BASE + "/" + identity)) == result
    assert result["files"][0]["id"] == file["id"] and result["files"][0]["family"] == file["family"]
    assert client.get("/bridge/drive/files/" + file["id"] + "/content").content == b"original"
    with connection() as db:
        assert (
            db.execute("SELECT data_owner FROM files WHERE id=%s", (file["id"],)).fetchone()["data_owner"]
            == user["data_owner"]
        )
        assert db.execute("SELECT parent_id FROM file_folders WHERE id=%s", (folder["id"],)).fetchone()[
            "parent_id"
        ] == UUID(body["folder"])
        assert (
            db.execute("SELECT revision FROM files WHERE id=%s", (nested["id"],)).fetchone()["revision"]
            == nested["revision"]
        )
    cancelled = str(uuid4())
    assert ok(client.delete(BASE + "/" + cancelled)) == {"cancelled": True}
    assert apply(client, body, view, cancelled).status_code == 409
    stranger, _ = paired(account()[0], ["drive"])
    assert stranger.get(BASE + "/" + identity).status_code == 404
    assert stranger.delete(BASE + "/" + identity).status_code == 409
    assert apply(client, {**body, "binding_fingerprint": "b" * 64}, view, identity).status_code == 409
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert client.get(BASE + "/" + identity).status_code in (401, 403)


def test_pending_real_rls_late_begin_multipart_and_replay(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    original = upload_body(user)
    body = plan(user, file)
    body["uploads"] = [dict(request_id=request, body=original)]
    view = preview(client, body)
    assert view["uploads"][0]["state"] == "not_started"
    result = ok(apply(client, body, view))
    item = result["uploads"][0]
    # Retired original routing never reserves a stage, even after explicit migration.
    assert client.post("/bridge/drive/uploads/" + request, json=original).status_code == 410
    with connection() as db:
        assert not db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (item["id"],)).fetchone()
    assert (
        client.post(
            "/bridge/drive/upload",
            data=dict(workspace=str(user["legacy_target"]), request_id=request, sha256=original["sha256"]),
            files={"file": ("queued.txt", b"queued", "text/plain")},
        ).status_code
        == 410
    )
    session = ok(client.post("/bridge/drive/uploads/" + request, json=item["next_body"]))
    assert session["id"] == item["id"]
    ok(client.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["folder_id"] == body["folder"]
    assert ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]


def test_pending_upload_completion_and_lost_original_reply(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    original = upload_body(user)
    session = historical_stage(user, device, request, original)
    body = plan(user, file)
    body["uploads"] = [dict(request_id=request, body=original)]
    view = preview(client, body)
    assert not view["ready"]
    assert apply(client, body, view).status_code == 409
    assert client.post('/bridge/drive/uploads/'+request,json=original).status_code==410
    resume(client,body,view,session['id'])
    ok(client.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    completed = preview(client, body)
    assert completed["uploads"][0]["state"] == "completed"
    assert apply(client, body, view).status_code == 409
    result = ok(apply(client, body, completed))
    assert {r["id"] for r in result["files"]} == {saved["id"], file["id"]}
    # The explicit original transfer retains its receipt; the retired begin stays closed.
    assert client.post("/bridge/drive/uploads/" + request, json=original).status_code==410
    assert ok(client.get('/bridge/drive/uploads/'+session['id']))['completed']
    assert ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]


def test_destination_trash_after_preview_and_at_lock(isolated_database, monkeypatch, tmp_path):
    from server import drive_binding_migration as migration

    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    folder = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Target")))
    body = plan(user, file)
    body.update(folder=folder["id"], new_name=None)
    view = preview(client, body)
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    waiting = Event()
    real_connection = migration.connection

    class Observed:
        def __init__(self, db):
            self.db = db

        def __getattr__(self,name):
            return getattr(self.db,name)

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock(hashtextextended(%s,0))" in sql:
                waiting.set()
            return self.db.execute(sql, params)

    @contextmanager
    def observed(user_id=None):
        with real_connection(user_id) as db:
            yield Observed(db)

    monkeypatch.setattr(migration, "connection", observed)
    with ThreadPoolExecutor() as pool:
        with connection() as concurrent:
            concurrent.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(body["legacy_target"]),)
            )
            future = pool.submit(apply, client, body, view)
            assert waiting.wait(3)
            concurrent.execute(
                "UPDATE file_folders SET trashed=true,revision=revision+1 WHERE id=%s", (folder["id"],)
            )
        assert future.result(timeout=5).status_code == 404
    with connection() as db:
        assert (
            db.execute("SELECT folder_id FROM files WHERE id=%s", (file["id"],)).fetchone()["folder_id"]
            is None
        )


def test_second_device_adopts_same_ids_and_rebases_only_proven_move(isolated_database, monkeypatch, tmp_path):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, _ = paired(owner, ["drive"])
    body = plan(user, file)
    ok(apply(a, body, preview(a, body)))
    adopted = {
        **body,
        "new_name": None,
        "adopt": True,
        "uploads": [
            dict(
                request_id=str(uuid4()),
                body=upload_body(user, replaces=file["id"], revision=file["revision"]),
            )
        ],
    }
    view = preview(b, adopted)
    assert view["adopt"] and view["uploads"][0]["replacement_revision"] == file["revision"] + 1
    result = ok(apply(b, adopted, view))
    assert result["files"] == [] and result["folders"] == []
    assert result["uploads"][0]["next_body"]["revision"] == file["revision"] + 1
    with connection() as db:
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (file["id"],))
    assert b.post(BASE + "/preview", json=adopted).status_code == 409


def test_stale_preview_and_wrong_acl_empty_target(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    body = plan(user, file)
    view = preview(client, body)
    with connection() as db:
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (file["id"],))
    assert apply(client, body, view).status_code == 409
    other, person = account()
    folder = ok(other.post("/api/file-folders", json=dict(id=str(uuid4()), name="Other")))
    project=uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Other concrete project')",(project,person['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,user['id']))
        db.execute('UPDATE file_folders SET data_owner=%s WHERE id=%s',(DataOwner(person['id'],project),folder['id']))
    body.update(folder=folder["id"], new_name=None)
    assert client.post(BASE + "/preview", json=body).status_code == 409


def test_shared_acl_and_all_versions_keep_original_identity(isolated_database, monkeypatch, tmp_path):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    member, person = account()
    b, _ = paired(member, ["drive"])
    project=uuid4();user['data_owner']=DataOwner(user['id'],project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Shared project materials')",(project,user['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s',(user['data_owner'],file['id']))
    body = plan(user, file)
    assert b.post(BASE + "/preview", json=body).status_code == 403
    newer = ok(
        a.post(
            "/bridge/drive/upload",
            data=dict(
                replaces=file["id"],
                revision=file["revision"],
                request_id=str(uuid4()),
                sha256=hashlib.sha256(b"newer").hexdigest(),
            ),
            files={"file": ("original.txt", b"newer", "text/plain")},
        )
    )
    body["files"] = [newer["id"]]
    with connection() as db:
        db.execute(
            "UPDATE project_collection_members SET role='editor' WHERE project_id=%s AND user_id=%s",
            (project, person["id"]),
        )
        versions = db.execute(
            "SELECT id,sha256,data_owner,family FROM files WHERE family=%s ORDER BY id", (file["family"],)
        ).fetchall()
    view = preview(b, body)
    with connection() as db:
        db.execute(
            "UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",
            (project, person["id"]),
        )
    assert apply(b, body, view).status_code == 403
    with connection() as db:
        db.execute(
            "UPDATE project_collection_members SET role='editor' WHERE project_id=%s AND user_id=%s",
            (project, person["id"]),
        )
    ok(apply(b, body, preview(b, body)))
    with connection() as db:
        after = db.execute(
            "SELECT id,sha256,data_owner,family FROM files WHERE family=%s ORDER BY id", (file["family"],)
        ).fetchall()
        assert after == versions
        assert {
            r["folder_id"]
            for r in db.execute("SELECT folder_id FROM files WHERE family=%s", (file["family"],)).fetchall()
        } == {UUID(body["folder"])}
        assert (
            db.execute("SELECT data_owner FROM file_folders WHERE id=%s", (body["folder"],)).fetchone()[
                "data_owner"
            ]
            == user["data_owner"]
        )
    assert a.get("/bridge/drive/files/" + file["id"] + "/content").content == b"original"
    assert b.get("/bridge/drive/files/" + newer["id"] + "/content").content == b"newer"


def test_started_other_device_upload_blocks_move_and_original_finishes(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, second_device = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    original = upload_body(user, replaces=file["id"], revision=file["revision"])
    original["name"] = file["name"]
    request = str(uuid4())
    session = historical_stage(user, second_device, request, original)
    assert apply(a, body, view).status_code == 409
    with connection() as db:
        unchanged = db.execute("SELECT folder_id,revision FROM files WHERE id=%s", (file["id"],)).fetchone()
        assert unchanged["folder_id"] is None and unchanged["revision"] == file["revision"]
    resumed={**body,'uploads':[dict(request_id=request,transfer_id=session['id'],body=original)]}
    resume(b,resumed,preview(b,resumed),session['id'])
    ok(b.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["id"] == session["id"] and saved["family"] == file["family"]
    # A refreshes the current family version and requests fresh consent.
    body["files"] = [saved["id"]]
    ok(apply(a, body, preview(a, body)))
    assert b.post("/bridge/drive/uploads/" + request, json=original).status_code==410
    assert ok(b.get('/bridge/drive/uploads/'+session['id']))['completed']
    assert ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]
    adopted = {**body, "new_name": None, "adopt": True, "uploads": [dict(request_id=request, body=original)]}
    assert preview(b, adopted)["uploads"][0]["state"] == "completed"
    ok(apply(b, adopted, preview(b, adopted)))


@pytest.mark.parametrize("replacement", [True, False])
def test_begin_waiting_on_move_lock_rejects_stale_original_without_session(
    isolated_database, monkeypatch, tmp_path, replacement
):
    from server import drive_binding_migration as migration, drive_uploads
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, second = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    original = upload_body(
        user, **(dict(replaces=file["id"], revision=file["revision"]) if replacement else {})
    )
    if replacement:
        original["name"] = file["name"]
    request = str(uuid4())
    locked = Event()
    begin_waiting = Event()
    release = Event()
    real_inspect = migration.inspect

    def pause_after_inspect(db, body, user):
        result = real_inspect(db, body, user)
        locked.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(migration, "inspect", pause_after_inspect)
    real_connection = drive_uploads.connection

    class Observed:
        def __init__(self, db):
            self.db = db

        def __getattr__(self,name):
            return getattr(self.db,name)

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock(hashtextextended(%s,0))" in sql:
                begin_waiting.set()
            return self.db.execute(sql, params)

    @contextmanager
    def observed(user_id=None):
        with real_connection(user_id) as db:
            yield Observed(db)

    monkeypatch.setattr(drive_uploads, "connection", observed)
    with ThreadPoolExecutor() as pool:
        moved = pool.submit(apply, a, body, view)
        assert locked.wait(3)
        begun = pool.submit(b.post, "/bridge/drive/uploads/" + request, json=original)
        assert begun.result(timeout=3).status_code == 410
        assert not begin_waiting.is_set()
        release.set()
        assert moved.result(timeout=5).status_code == 200
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM drive_uploads WHERE device_id=%s AND metadata->>'request_id'=%s",
            (second["id"], request),
        ).fetchone()

    adopted = {**body, "new_name": None, "adopt": True, "uploads": [dict(request_id=request, body=original)]}
    proposal = preview(b, adopted)
    result = ok(apply(b, adopted, proposal))
    approved = result["uploads"][0]
    session = ok(b.post("/bridge/drive/uploads/" + request, json=approved["next_body"]))
    assert session["id"] == approved["id"]
    ok(b.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["folder_id"] == body["folder"]
    assert ok(b.post("/bridge/drive/uploads/" + request, json=approved["next_body"]))["completed"]


def test_legacy_root_guard_preserves_receipts_and_normal_account_upload(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    legacy = dict(
        workspace=str(user["legacy_target"]), request_id=request, sha256=hashlib.sha256(b"old").hexdigest()
    )
    prior = historical_file(user,device,request,'receipt.txt',b'old')
    with connection() as db:
        original_receipt=db.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(prior['id'],)).fetchone()['upload_fingerprint']
    body = plan(user, file)
    body["files"].append(prior["id"])
    ok(apply(a, body, preview(a, body)))
    assert a.post('/bridge/drive/upload',data=legacy,files={'file':('receipt.txt',b'old','text/plain')}).status_code==410
    assert a.get('/bridge/drive/files/'+prior['id']+'/content').content==b'old'
    with connection() as db:
        assert db.execute('SELECT upload_fingerprint FROM files WHERE id=%s',(prior['id'],)).fetchone()['upload_fingerprint']==original_receipt
    assert a.post('/bridge/drive/upload',data={**legacy,'request_id':str(uuid4())},files={'file':('new.txt',b'old','text/plain')}).status_code==410
    normal = ok(
        a.post(
            "/bridge/drive/upload",
            data=dict(request_id=str(uuid4()), sha256=legacy["sha256"]),
            files={"file": ("normal.txt", b"old", "text/plain")},
        )
    )
    assert normal["folder_id"] is None
    resumable = upload_body(user)
    resumable.pop("workspace")
    session = ok(a.post("/bridge/drive/uploads/" + str(uuid4()), json=resumable))
    ok(a.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    assert ok(a.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["folder_id"] is None


def test_multipart_legacy_root_rechecks_after_object_put(isolated_database, monkeypatch, tmp_path):
    from server import files,drive_binding_migration as migration
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, _ = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    inspected,release,uploaded = Event(),Event(),Event()
    real=migration.inspect
    def paused_inspect(*args):
        result=real(*args);inspected.set()
        assert release.wait(5)
        return result
    def forbidden_put(*args,**kwargs):
        uploaded.set()
        raise AssertionError('Retired multipart routing must stop before object IO')
    monkeypatch.setattr(migration,'inspect',paused_inspect)
    monkeypatch.setattr(files.Objects,'put',forbidden_put)
    with ThreadPoolExecutor() as pool:
        moving=pool.submit(apply,a,body,view)
        assert inspected.wait(3)
        try:
            pending=pool.submit(b.post,'/bridge/drive/upload',
                data=dict(workspace=str(user['legacy_target']),request_id=str(uuid4()),sha256=hashlib.sha256(b'late').hexdigest()),
                files={'file':('late.txt',b'late','text/plain')})
            assert pending.result(timeout=3).status_code==410
            assert not uploaded.is_set()
        finally:release.set()
        assert moving.result(timeout=5).status_code==200
    rows=a.get('/bridge/drive/inventory').json()['items']
    assert len(rows)==1 and rows[0]['id']==file['id'] and rows[0]['sha256']==file['sha256']
    assert a.get('/bridge/drive/files/'+file['id']+'/content').content==b'original'
