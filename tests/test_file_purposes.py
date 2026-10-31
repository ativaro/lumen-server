import hashlib
import pytest
from server.data_ownership import DataOwner
from uuid import uuid4, uuid5
from pathlib import Path
from psycopg.types.json import Jsonb
from fastapi.testclient import TestClient
from test_auth import account
from server.app import app
from server.db import connection, migrate
from server.files import immutable_file


def test_app_files_stay_in_apps_and_explicit_copies_are_independent(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    from test_storage import configure

    data_target = configure(owner, user, monkeypatch, tmp_path, "filesystem")
    assert owner.put("/api/storage/classes/data", json={"target_id": data_target}).status_code == 200
    device = owner.post(
        "/api/devices", json={"name": "Native", "capabilities": ["tasks", "artifacts", "notes"]}
    ).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    context = native.post(
        "/bridge/context-files/" + str(uuid4()), json={"name": "Gedächtnis", "text": "Private context"}
    ).json()
    assert context["purpose"] == "context"
    assert context["storage_target"] == "local-data"
    data = b"note attachment"
    checksum = hashlib.sha256(data).hexdigest()
    attachment = native.post("/bridge/notes/assets/" + checksum, content=data).json()
    assert attachment["purpose"] == "note_asset"
    query = {}
    assert owner.get("/api/files", params=query).json() == []
    assert owner.get("/api/search", params={**query, "q": "Gedächtnis"}).json() == []
    for item in (context, attachment):
        path = "/api/files/" + item["id"]
        assert owner.get(path + "/content").status_code == 200
        assert owner.patch(path, json={"name": "bad", "revision": 1}).status_code == 409
        assert owner.put(path + "/favorite", json={"favorite": True}).status_code == 409
        assert stranger.post(path + "/save", json={}).status_code == 404
    saved = owner.post("/api/files/" + context["id"] + "/save", json={})
    assert saved.status_code == 200, saved.text
    saved = saved.json()
    assert saved["purpose"] == "user" and saved["saved_from"] == context["id"]
    assert saved["storage_target"] == data_target
    assert saved["id"] != context["id"]
    assert owner.post("/api/files/" + context["id"] + "/save", json={}).json()["id"] == saved["id"]
    assert [r["id"] for r in owner.get("/api/files", params=query).json()] == [saved["id"]]
    assert (
        owner.patch(
            "/api/files/" + saved["id"], json={"name": "My document.txt", "revision": 1, "trashed": True}
        ).status_code
        == 200
    )
    assert owner.get("/api/files/" + context["id"] + "/content").content == b"Private context"
    assert native.get("/bridge/notes/assets/" + checksum).content == data
    usage = owner.get("/api/files-storage", params=query).json()
    assert usage["files"] == len(b"Private context")
    assert usage["application"] == len(b"Private context") + len(data)
    assert usage["used"] == usage["files"] + usage["application"]
    memory = owner.post(
        "/api/documents",
        json={
            "kind": "memory",
            "title": "My memory",
            "body": "Private fact",
        },
    ).json()
    export = owner.get("/api/documents/" + memory["id"] + "/export")
    assert export.status_code == 200 and b"Private fact" in export.content
    assert "attachment" in export.headers["content-disposition"]
    assert stranger.get("/api/documents/" + memory["id"] + "/export").status_code == 404
    assert owner.get("/api/files", params=query).json() == []


@pytest.fixture
def old_file_schema(monkeypatch,request):
    from server import db as database
    def legacy_schema():
        with connection() as db:
            db.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY)')
            for path in sorted((Path(__file__).parents[1]/'server/migrations').glob('*.sql')):
                if path.name>='057':break
                db.execute(path.read_text())
                db.execute('INSERT INTO schema_migrations VALUES(%s)',(path.name,))
    with monkeypatch.context() as setup:
        setup.setattr(database,'migrate',legacy_schema)
        request.getfixturevalue('isolated_database')


def test_migration_uses_provenance_and_preserves_organized_or_ambiguous_files(monkeypatch,tmp_path,old_file_schema):
    from server.identity import create_user
    from server.files import storage
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    workspace=uuid4();automatic,organized,ambiguous=(uuid4() for _ in range(3))
    checksum=hashlib.sha256(b'asset').hexdigest();asset=uuid5(workspace,'note-asset:'+checksum)
    contents={automatic:b'content',organized:b'content',ambiguous:b'content',asset:b'asset'}
    with connection() as db:
        user=create_user(uuid4().hex+'@test.invalid','Legacy owner','synthetic legacy test password',db=db)
        db.execute("INSERT INTO workspaces(id,owner_id,title,private) VALUES(%s,%s,'Original private data',true)",(workspace,user['id']))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(workspace,user['id']))
        for identity,name,revision in ((automatic,'Report.md',1),(organized,'User name.md',2),(ambiguous,'Gedächtnis · internal-looking.txt',1),(asset,'Notizanhang-'+checksum,1)):
            raw=contents[identity]
            db.execute("INSERT INTO files(id,family,workspace_id,author_id,name,mime,size,sha256,revision) VALUES(%s,%s,%s,%s,%s,'text/plain',%s,%s,%s)",(identity,identity,workspace,user['id'],name,len(raw),hashlib.sha256(raw).hexdigest(),revision))
        for identity in (automatic,organized):
            task=uuid4()
            db.execute("INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,idempotency_key,request_hash,artifact_id,conversation_id) VALUES(%s,%s,%s,'Report','Report','summary',%s,'legacy-proof',%s,%s)",(task,workspace,user['id'],str(task),identity,task))
        db.execute("INSERT INTO documents(id,workspace_id,author_id,kind,title,note_assets) VALUES(%s,%s,%s,'note','Note',%s)",(uuid4(),workspace,user['id'],Jsonb([{'path':'attachments/'+checksum+'.bin','sha256':checksum}])))
    for identity,raw in contents.items():(storage()/str(identity)).write_bytes(raw)
    from server.db import close_pool
    close_pool()
    migrate(ownership_cutover=True)
    owner=TestClient(app,client=(uuid4().hex,50000))
    response=owner.post('/api/auth/login',json={'email':user['email'],'password':'synthetic legacy test password'},headers={'Origin':'http://testserver'})
    assert response.status_code==200,response.text
    owner.headers.update({'Origin':'http://testserver','X-Lumen-CSRF':response.json()['csrf']})
    for identity,purpose in ((automatic,'task_result'),(organized,'user'),(ambiguous,'user'),(asset,'note_asset')):
        response=owner.get('/api/files/'+str(identity))
        assert response.status_code==200,response.text
        assert response.json()['purpose']==purpose
        assert owner.get('/api/files/'+str(identity)+'/content').content==contents[identity]
    assert {r['id'] for r in owner.get('/api/files').json()}=={str(organized),str(ambiguous)}
    with connection(user['id']) as db:
        assert {r['data_owner'] for r in db.execute('SELECT data_owner FROM files')}=={DataOwner(user['id'])}


def test_cache_measurement_does_not_follow_links(monkeypatch, tmp_path):
    from server.files import cache_usage

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    user, workspace = uuid4(), uuid4()
    root = tmp_path / "engines" / str(user) / str(workspace) / "cache"
    root.mkdir(parents=True)
    (root / "cached").write_bytes(b"abc")
    external = tmp_path / "external"
    external.mkdir()
    (external / "secret").write_bytes(b"do not count")
    (root / "outside").symlink_to(external, target_is_directory=True)
    assert cache_usage(user, workspace) == 3
    assert cache_usage(uuid4(), workspace) == 0
