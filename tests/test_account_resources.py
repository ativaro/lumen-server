from uuid import uuid4
import pytest
from test_auth import account
from server.db import close_pool, connection, migrate as migrate_current
from server.data_ownership import DataOwner
from test_photos import upload
from test_ownership_migrations import legacy_database


@pytest.fixture(autouse=True)
def synthetic_storage_capacity(request):
    request.getfixturevalue('legacy_database' if 'legacy_database' in request.fixturenames else 'isolated_database')
    # Temporary contract data must not depend on the host's production reserve budget.
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")


def project_owner(owner,guest,role='reader'):
    project=uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Shared materials')",(project,owner['id']))
        db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)',(project,guest['id'],role))
    return DataOwner(owner['id'],project)


def test_account_lists_preserve_rights_pagination_and_legacy_filters(
    isolated_database, monkeypatch, tmp_path
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, a = account()
    reader, b = account()
    foreign, c = account()
    shared = project_owner(a,b)
    scopes = [
        (owner, DataOwner(a["id"])),
        (owner, shared),
        (reader, DataOwner(b["id"])),
        (foreign, DataOwner(c["id"])),
    ]
    notes, photos, conversations = {}, {}, {}
    for client, scope in scopes:
        from server.content import Document, store_document

        actor = a if client is owner else b if client is reader else c
        note = store_document(
            Document(data_owner=scope, title="Note", body="#plan", collection="Collection"), actor
        )
        notes[scope] = {**note, "id": str(note["id"])}
        photos[scope] = upload(client, scope)
        conversations[scope] = []
        for _ in range(4):
            result = client.post("/api/tasks", json={"prompt": "Synthetic", "idempotency_key": str(uuid4())})
            result.raise_for_status()
            conversations[scope].append(result.json()["id"])
            with connection() as db:
                db.execute("UPDATE tasks SET data_owner=%s WHERE id=%s", (scope, result.json()["id"]))
    own = DataOwner(b["id"])
    profile = reader.get("/api/me").json()
    assert profile["can_create"] is True
    assert "workspaces" not in profile and "default_storage_id" not in profile
    assert owner.post("/api/workspaces", json={"title": "Removed"}).status_code == 404
    assert owner.get(f"/api/workspaces/{shared.project_id}/members").status_code == 404
    result = reader.get("/api/documents", params={"q": "#plan"})
    result.raise_for_status()
    assert {r["id"] for r in result.json()} == {notes[own]["id"], notes[shared]["id"]}
    assert {r["id"]: r["can_write"] for r in result.json()} == {
        notes[own]["id"]: True,
        notes[shared]["id"]: False,
    }
    assert reader.get("/api/documents/" + notes[shared]["id"]).json()["can_write"] is False
    collection = reader.get("/api/note-collections").json()[0]
    assert (collection["name"], collection["count"]) == ("Collection", 2)
    assert collection["can_write"] is False and "storage_ids" not in collection
    assert reader.get("/api/files-storage").status_code == 200
    created = reader.post("/api/documents", json={"title": "Default", "body": "personal"})
    created.raise_for_status()
    assert "workspace_id" not in created.json()
    with connection() as db:
        assert (
            db.execute(
                "SELECT data_owner FROM documents WHERE id=%s", (created.json()["id"],)
            ).fetchone()["data_owner"]
            == own
        )
    assert (
        reader.patch(
            "/api/documents/" + notes[shared]["id"], json={"revision": 1, "title": "Denied", "body": "no"}
        ).status_code
        == 403
    )
    seen = []
    after = None
    while True:
        page = reader.get("/api/drive/inventory", params={"limit": 1, **({"after": after} if after else {})})
        page.raise_for_status()
        seen += page.json()["items"]
        after = page.json()["next"]
        if not after:
            break
    assert {r["id"] for r in seen} == {photos[own]["id"], photos[shared]["id"]}
    first = reader.get("/api/photos", params={"limit": 1})
    first.raise_for_status()
    second = reader.get("/api/photos", params={"limit": 1, "after": first.json()["next_cursor"]})
    second.raise_for_status()
    assert {r["id"] for r in first.json()["items"] + second.json()["items"]} == {
        photos[own]["id"],
        photos[shared]["id"],
    }
    assert reader.get("/api/photos/settings").json()["available"]
    assert reader.get("/api/photos/albums").status_code == 200
    first = reader.get("/api/conversations")
    first.raise_for_status()
    second = reader.get("/api/conversations", params={"before": first.json()["next"]})
    second.raise_for_status()
    assert len(first.json()["items"]) == 5 and len(second.json()["items"]) == 3
    assert {r["conversation_id"] for r in first.json()["items"] + second.json()["items"]} == set(
        conversations[own] + conversations[shared]
    )
    assert (
        owner.post("/api/documents", json={"workspace_id": str(shared.project_id), "title": "Old client"}).status_code == 422
    )
    schema = owner.get("/openapi.json").json()
    for route in ("documents", "photos", "photos/albums", "note-collections"):
        assert not any(
            p["name"] == "workspace" for p in schema["paths"]["/api/" + route]["get"].get("parameters", [])
        )
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (shared.project_id, b["id"]))
    assert {r["id"] for r in reader.get("/api/documents").json()} == {notes[own]["id"], created.json()["id"]}
    assert {r["id"] for r in reader.get("/api/drive/inventory").json()["items"]} == {photos[own]["id"]}
    assert reader.get("/api/documents/" + notes[shared]["id"]).status_code == 404
    with connection() as db:
        assert db.execute(
            "SELECT data_owner FROM documents WHERE id=%s", (notes[shared]["id"],)
        ).fetchone()["data_owner"] == shared


def test_resource_destinations_and_unavailable_personal_owner_fail_closed(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, a = account()
    reader, b = account()
    folder = owner.post("/api/file-folders", json={"name": "Existing destination"})
    folder.raise_for_status()
    folder_id = folder.json()["id"]

    def upload_to(client, **fields):
        return client.post("/api/files", data=fields, files={"file": ("test.txt", b"preserve", "text/plain")})

    assert upload_to(reader, folder=folder_id).status_code == 404
    assert upload_to(owner, folder=str(uuid4())).status_code == 404
    target = upload_to(owner, folder=folder_id, request_id=str(uuid4()))
    target.raise_for_status()
    assert "workspace_id" not in target.json()
    assert target.json()["folder_id"] == folder_id
    assert upload_to(owner, workspace=str(b["id"]), folder=folder_id).status_code == 410
    with connection() as db:
        grant=uuid4()
        db.execute("INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role) VALUES(%s,'folder',%s,%s,%s,'reader')",(grant,folder_id,a['id'],b['id']))
    assert upload_to(reader, folder=folder_id).status_code == 403
    folders = reader.get("/api/file-folders").json()
    assert next(row for row in folders if row["id"] == folder_id)["can_write"] is False
    with connection() as db:
        db.execute(
            "UPDATE drive_shares SET role='editor' WHERE id=%s",
            (grant,),
        )
    child = reader.post("/api/file-folders", json={"name": "Child", "parent_id": folder_id})
    child.raise_for_status()
    assert "workspace_id" not in child.json()
    with connection() as db:
        assert (
            db.execute("SELECT data_owner FROM file_folders WHERE id=%s", (child.json()["id"],)).fetchone()[
                "data_owner"
            ]
            == DataOwner(a["id"])
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 200
    with connection() as db:
        db.execute(
            "DELETE FROM drive_shares WHERE id=%s", (grant,)
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 404
    # If account ownership resolution is temporarily unavailable, explicit existing
    # resources stay readable and a new root upload must not fall back to another target.
    from fastapi import HTTPException
    from server import files,content
    def unavailable(_user):
        raise HTTPException(409,'Ownership temporarily unavailable')
    monkeypatch.setattr(files,'personal_owner',unavailable)
    monkeypatch.setattr(content,'personal_owner',unavailable)
    assert owner.get("/api/files/" + target.json()["id"]).status_code == 200
    assert upload_to(owner).status_code == 409
    assert owner.post("/api/documents", json={"title": "No fallback"}).status_code == 409
    with connection() as db:
        kept = db.execute(
            "SELECT data_owner,size FROM files WHERE id=%s", (target.json()["id"],)
        ).fetchone()
    assert kept["data_owner"] == DataOwner(a["id"]) and kept["size"] == 8


def test_legacy_upload_only_replays_existing_receipts_or_checks_resource_target(
    legacy_database, monkeypatch, tmp_path
):
    import hashlib
    import io
    import json
    from uuid import uuid5
    from fastapi.testclient import TestClient
    from psycopg.types.json import Jsonb
    from server.app import app
    from server import drive_uploads
    from server.identity import digest
    from server.storage import Objects, target

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "objects"))
    db=legacy_database
    user,device,private,legacy,project,folder,wrong=(uuid4() for _ in range(7))
    token="synthetic-retro-transfer-"+str(uuid4())
    db.execute("INSERT INTO users(id,email,name,password_hash) VALUES(%s,%s,'Synthetic','unused')",(user,str(user)+'@test.invalid'))
    for scope,personal in ((private,True),(legacy,False)):
        db.execute("INSERT INTO workspaces(id,title,private,owner_id) VALUES(%s,'Historical',%s,%s)",(scope,personal,user))
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(scope,user))
    db.execute("INSERT INTO project_collections(id,owner_id,title,legacy_scope) VALUES(%s,%s,'Project',%s)",(project,user,legacy))
    db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'manager')",(project,user))
    db.execute("INSERT INTO devices(id,user_id,name,token_hash,capabilities) VALUES(%s,%s,'Retro desktop',%s,ARRAY['drive'])",(device,user,digest(token)))
    for identity,scope in ((folder,legacy),(wrong,private)):
        db.execute("INSERT INTO file_folders(id,workspace_id,name) VALUES(%s,%s,'Explicit')",(identity,scope))
    queued=[]
    for name,payload,completed in (("queued.txt",b"keep",False),("stored.txt",b"stored",True)):
        request=uuid4();key=uuid5(device,str(legacy)+':'+str(request));sha=hashlib.sha256(payload).hexdigest()
        body=dict(workspace=str(legacy),name=name,size=len(payload),sha256=sha,mime='text/plain',folder=None,replaces=None,revision=None)
        db.execute("""INSERT INTO drive_uploads(id,user_id,device_id,workspace_id,size,received,metadata,completed)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(key,user,device,legacy,len(payload),len(payload) if completed else 2,
                Jsonb({**body,'request_id':str(request)}),completed))
        if completed:
            destination=target(category='data')
            Objects(destination).put(str(key),io.BytesIO(payload))
            proof=hashlib.sha256(json.dumps([str(legacy),name,str(None),str(None),None,sha]).encode()).hexdigest()
            db.execute("""INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,storage_target,upload_fingerprint)
                VALUES(%s,%s,%s,%s,'text/plain',%s,%s,%s,%s,%s)""",(key,legacy,user,name,len(payload),sha,key,destination['id'],proof))
        else:
            drive_uploads.stage(key).write_bytes(payload[:2])
        queued.append(dict(request_id=str(request),transfer_id=str(key),body=body,payload=payload))
    original=db.execute("SELECT id,upload_fingerprint,sha256 FROM files").fetchone()
    db.close()
    close_pool()
    migrate_current(ownership_cutover=True)
    client=TestClient(app,headers={'Authorization':'Bearer '+token})
    pending,stored=queued
    plan=dict(binding_fingerprint='a'*64,legacy_target=str(legacy),folder=str(folder),new_name=None,
              files=[stored['transfer_id']],folders=[],uploads=[{k:v for k,v in item.items() if k!='payload'} for item in queued])
    base='/bridge/drive/migrations'
    def current():
        response=client.post(base+'/preview',json=plan)
        assert response.status_code==200,response.text
        return response.json()
    def approve(item,view,body=None):
        return client.post(base+'/uploads/'+item['transfer_id']+'/resume',
            json=dict(plan=body or plan,fingerprint=view['fingerprint']))
    assert client.post('/bridge/drive/uploads/'+pending['request_id'],json=pending['body']).status_code==410
    assert client.post('/bridge/drive/upload',data={'workspace':str(legacy),'request_id':str(uuid4()),'sha256':hashlib.sha256(b'changed').hexdigest()},files={'file':('bad.txt',b'changed')}).status_code==410
    view=current()
    tampered={**plan,'uploads':[{**plan['uploads'][0],'body':{**pending['body'],'sha256':'b'*64}},plan['uploads'][1]]}
    assert approve(pending,view,tampered).status_code==409
    assert approve(pending,view,{**plan,'folder':str(wrong)}).status_code==409
    assert approve(pending,view).status_code==200
    assert client.put('/bridge/drive/uploads/'+pending['transfer_id'],params={'offset':2},content=b'ep').status_code==200
    completed=client.post('/bridge/drive/uploads/'+pending['transfer_id']+'/finish')
    assert completed.status_code==200,completed.text
    assert completed.json()['id']==pending['transfer_id']
    assert approve(stored,current()).status_code==200
    replay=client.post('/bridge/drive/uploads/'+stored['transfer_id']+'/finish')
    assert replay.status_code==200,replay.text
    assert replay.json()['id']==stored['transfer_id']
    assert client.post('/bridge/drive/uploads/'+stored['transfer_id']+'/finish').json()['id']==stored['transfer_id']
    view=current()
    moved=client.post(base+'/'+str(uuid4()),json=dict(plan=plan,fingerprint=view['fingerprint']))
    assert moved.status_code==200,moved.text
    for item in queued:
        assert client.get('/bridge/drive/files/'+item['transfer_id']+'/content').content==item['payload']
    with connection() as now:
        kept=now.execute('SELECT id,upload_fingerprint,sha256,data_owner FROM files WHERE id=%s',(stored['transfer_id'],)).fetchone()
        assert (kept['id'],kept['upload_fingerprint'],kept['sha256'])==tuple(original)
        assert kept['data_owner']==DataOwner(user,project)
        assert now.execute('SELECT count(*) n FROM files').fetchone()['n']==2
        assert now.execute('SELECT data_owner FROM drive_uploads WHERE id=%s',(pending['transfer_id'],)).fetchone()['data_owner']==DataOwner(user,project)


def test_album_references_preserve_source_acl_and_hide_revoked_titles(isolated_database):
    owner, a = account()
    collector, b = account()
    stranger, c = account()
    source_owner=project_owner(a,b)
    album_owner=project_owner(b,c)
    photo = upload(owner, source_owner, "Private title.png")
    foreign = upload(stranger, DataOwner(c["id"]), "Never disclosed.png")
    album = collector.post("/api/photos/albums", json={"title": "My references"})
    album.raise_for_status()
    album = album.json()
    with connection() as db:
        db.execute('UPDATE photo_albums SET data_owner=%s WHERE id=%s',(album_owner,album['id']))
    route = "/api/photos/albums/" + album["id"]
    assert collector.put(route + "/items", json={"files": [foreign["id"]]}).status_code == 404
    added = collector.put(route + "/items", json={"files": [photo["id"]]})
    added.raise_for_status()
    selection = {"files": [{"id": photo["id"], "revision": photo["revision"]}], "album_id": album["id"]}
    assert (
        collector.post(
            "/api/photos/organize",
            json={**selection, "action": "album-add", "workspace_id": str(source_owner.project_id)},
        ).status_code
        == 422
    )
    removed = collector.post("/api/photos/organize", json={**selection, "action": "album-remove"})
    removed.raise_for_status()
    assert collector.get(route).json()["count"] == 0
    readded = collector.post("/api/photos/organize", json={**selection, "action": "album-add"})
    readded.raise_for_status()
    assert (
        collector.post(
            "/api/photos/organize", json={"files": selection["files"], "action": "trash"}
        ).status_code
        == 403
    )
    assert collector.get(route).json()["count"] == 1
    assert [p["id"] for p in collector.get("/api/photos", params={"album": album["id"]}).json()["items"]] == [
        photo["id"]
    ]
    assert stranger.get(route).json()["count"] == 0
    assert stranger.get(route).json()["covers"] == []
    assert stranger.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    assert stranger.get("/api/photos/" + photo["id"]).status_code == 404
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (source_owner.project_id, b["id"])
        )
    assert collector.get(route).json()["count"] == 0
    assert collector.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    with connection() as db:
        original = db.execute("SELECT id,data_owner,name FROM files WHERE id=%s", (photo["id"],)).fetchone()
        ref = db.execute(
            "SELECT source_id,data_owner FROM photo_album_items WHERE album_id=%s", (album["id"],)
        ).fetchone()
    assert str(original["id"]) == photo["id"] and original["data_owner"] == source_owner
    assert ref["source_id"] == original["id"] and ref["data_owner"] == source_owner


def test_photo_settings_use_library_identity_and_preserve_revision(isolated_database):
    owner, a = account()
    reader, b = account()
    source_owner=project_owner(a,b)
    photo = upload(owner, source_owner)
    before = owner.get("/api/photos/settings").json()["libraries"][0]
    assert "workspace_id" not in before and before["can_manage"]
    seen = reader.get("/api/photos/settings", params={"library_id": before["id"]})
    seen.raise_for_status()
    assert not seen.json()["can_manage"]
    body = {
        "library_id": before["id"],
        "revision": before["revision"],
        "enabled": False,
        "folder_id": before["folder_id"],
    }
    assert (
        owner.put("/api/photos/settings", json={**body, "workspace_id": str(source_owner.project_id)}).status_code
        == 422
    )
    assert (
        owner.post(
            "/api/photos/imports", json={"source_id": str(uuid4()), "workspace_id": str(source_owner.project_id)}
        ).status_code
        == 422
    )
    assert reader.put("/api/photos/settings", json=body).status_code == 403
    updated = owner.put("/api/photos/settings", json=body)
    updated.raise_for_status()
    assert updated.json()["id"] == before["id"] and updated.json()["revision"] == before["revision"] + 1
    assert owner.put("/api/photos/settings", json=body).status_code == 409
    assert owner.get("/api/photos").json()["items"] == []
    assert owner.get("/api/files/" + photo["id"] + "/content").status_code == 200


def test_ocr_copy_uses_personal_target_and_replays_legacy_receipt(legacy_database, monkeypatch):
    from uuid import uuid5
    from fastapi.testclient import TestClient
    from server.app import app
    from argon2 import PasswordHasher
    from test_ownership_migrations import seed_legacy

    db=legacy_database
    c=seed_legacy(db)
    source_owner=DataOwner(c.owner,c.projects[0])
    personal=uuid4()
    phrase='a sufficiently long test phrase'
    db.execute('UPDATE users SET password_hash=%s WHERE id=%s',(PasswordHasher().hash(phrase),c.reader))
    db.execute("INSERT INTO workspaces VALUES(%s,'Old personal notes',true,%s,now())",(personal,c.reader))
    db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')",(personal,c.reader))
    photo=c.files[1]
    db.execute("UPDATE files SET name='Lake.png',mime='image/png',folder_id=%s WHERE id=%s",(c.folders[1],photo))
    task,old_request=uuid4(),uuid4()
    db.execute("""INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,state,result,media_file,
        idempotency_key,request_hash,conversation_id,updated)
        VALUES(%s,%s,%s,'Kept OCR','OCR','photo_ocr','completed','synthetic text',%s,%s,%s,%s,
        '2026-10-20 10:30:00+00')""",(task,c.scopes[1],c.owner,photo,str(uuid4()),'a'*64,task))
    updated=db.execute('SELECT updated FROM tasks WHERE id=%s',(task,)).fetchone()[0]
    old_body=('synthetic text\n\n---\n\nQuelle: [Foto in Lumen Fotos öffnen]'
              f'(?app=photos&workspace={c.scopes[1]}&photo={photo}) · Dateiversion 1\n\n'
              f'Lokal erkannt am: {updated.isoformat()} · Tesseract (Deutsch/Englisch). Text vor Übernahme bearbeitbar.\n')
    old_note=uuid5(task,str(old_request))
    db.execute("""INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path,ai_override)
        VALUES(%s,%s,%s,'note','Reviewed',%s,'Reviewed.md',false)""",(old_note,personal,c.reader,old_body))
    email=db.execute('SELECT email FROM users WHERE id=%s',(c.reader,)).fetchone()[0]
    db.close()
    close_pool()
    migrate_current(ownership_cutover=True)
    reader=TestClient(app,client=(uuid4().hex,50000))
    login=reader.post('/api/auth/login',json={'email':email,'password':phrase},headers={'Origin':'http://testserver'})
    login.raise_for_status()
    reader.headers.update({'Origin':'http://testserver','X-Lumen-CSRF':login.json()['csrf']})
    route=f'/api/photos/text/{task}/note'
    request={'request_id':str(uuid4()),'title':'Reviewed','text':'synthetic text'}
    copied=reader.post(route,json=request)
    copied.raise_for_status()
    note=copied.json()
    assert note['can_write'] and 'workspace_id' not in note and 'data_owner' not in note
    assert '&workspace=' not in note['body']
    with connection() as current:
        assert current.execute('SELECT data_owner FROM documents WHERE id=%s',(note['id'],)).fetchone()['data_owner']==DataOwner(c.reader)
    historical={**request,'request_id':str(old_request)}
    replay=reader.post(route,json=historical)
    replay.raise_for_status()
    assert replay.json()['id']==str(old_note) and replay.json()['body']==old_body
    assert reader.post(route,json={**historical,'text':'changed'}).status_code==409
    assert reader.post(route,json={**historical,'title':'changed'}).status_code==409
    with connection() as current:
        current.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(source_owner.project_id,c.reader))
        original=current.execute('SELECT data_owner,body FROM documents WHERE id=%s',(old_note,)).fetchone()
    assert original['data_owner']==DataOwner(c.reader) and original['body']==old_body
    assert reader.post(route,json=historical).status_code==404
