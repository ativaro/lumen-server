from rust_tool_fixture import document_invoke
from server.data_ownership import DataOwner
from uuid import UUID, uuid4
from fastapi import HTTPException

import pytest
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke
from test_project_sync import paired
from server.db import connection
from server.files import immutable_file, _consumer_file


def endpoint(kind, identity):
    return f"/api/drive/shares/{kind}/{identity}"


def grant(client, file, recipient, kind="file", role="reader"):
    response = client.post(endpoint(kind, file["id"]), json={"email":recipient["email"], "revision":file["revision"], "role":role})
    assert response.status_code == 200, response.text
    return response.json()


def create(user, name="Shared.txt", purpose="user"):
    return immutable_file(uuid4(), DataOwner(user['id']), user, name, b"Shared content", purpose=purpose, mime="text/plain")


def test_single_file_share_is_scoped_read_only_and_revocable(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account(); stranger, other = account()
    file = create(who); private = create(who, "Private.txt"); internal = create(who, "Internal.txt", "context")
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Private note','Never shared')", (uuid4(),DataOwner(who['id']),who["id"]))
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (other["id"],))
    before = reader.get("/api/drive/inventory").json()
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 404
    share = grant(owner, file, recipient)
    assert share["recipient"]["id"] == str(recipient["id"])
    assert reader.get(f"/api/files/{file['id']}/content").content == b"Shared content"
    assert reader.get(f"/api/files/{private['id']}").status_code == 404
    assert reader.get(f"/api/files/{internal['id']}").status_code == 404
    assert stranger.get(f"/api/files/{file['id']}").status_code == 404
    inventory = reader.get("/api/drive/inventory").json()
    assert [f["id"] for f in inventory["items"]] == [str(file["id"])]
    assert inventory["items"][0]["shared_with_me"] and not inventory["items"][0]["can_write"]
    assert inventory["cursor"] != before["cursor"]
    assert reader.patch(f"/api/files/{file['id']}", json={"name":"Changed.txt","revision":1}).status_code == 403
    assert reader.post(endpoint("file", file["id"]), json={"email":other["email"],"revision":1}).status_code == 403
    assert reader.put(f"/api/files/{file['id']}/favorite", json={"favorite":True}).status_code == 200
    assert {p["id"] for p in reader.get(f"/api/files/{file['id']}/access").json()} == {str(who["id"]),str(recipient["id"])}
    with connection(recipient["id"]) as db:
        assert _consumer_file(db, file["id"], recipient)["id"] == file["id"]
        assert not db.execute("SELECT 1 FROM documents WHERE data_owner=%s", (DataOwner(who['id']),)).fetchone()
        assert db.execute('SELECT lumen_data_role(%s) role',(DataOwner(who['id']),)).fetchone()['role'] is None
    assert owner.delete(endpoint("file", file["id"])+"/"+share["id"], params={"revision":1}).status_code == 200
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 404
    assert reader.get("/api/drive/inventory").json()["items"] == []
    assert owner.get(f"/api/files/{file['id']}/content").content == b"Shared content"


def test_folder_share_inherits_without_exposing_ancestors_or_siblings(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account()
    def folder(name, parent=None):
        response = owner.post("/api/file-folders", json={"name":name,"parent_id":parent})
        assert response.status_code == 200, response.text
        return response.json()
    private = folder("Private parent"); shared = folder("Shared", private["id"]); child = folder("Child", shared["id"])
    hidden = folder("Sibling", private["id"])
    file = create(who); sibling = create(who, "Sibling.txt")
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (child["id"],file["id"]))
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (hidden["id"],sibling["id"]))
    share = grant(owner, shared, recipient, "folder")
    inventory = reader.get("/api/drive/inventory").json()
    assert {f["id"] for f in inventory["folders"]} == {shared["id"],child["id"]}
    assert [f["id"] for f in inventory["items"]] == [str(file["id"])]
    nested = folder("Added later", child["id"])
    assert nested["id"] in {f["id"] for f in reader.get("/api/drive/inventory").json()["folders"]}
    view = owner.get(endpoint("file",file["id"])).json()
    assert view["inherited"][0]["recipient"]["id"] == str(recipient["id"])
    assert view["inherited"][0]["folder"]["id"] == shared["id"]
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (hidden["id"],file["id"]))
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 404
    assert reader.get("/api/drive/inventory").json()["cursor"] != inventory["cursor"]
    assert owner.delete(endpoint("folder",shared["id"])+"/"+share["id"], params={"revision":1}).status_code == 200
    assert reader.get("/api/drive/inventory").json()["folders"] == []


def test_share_management_rejects_forged_stale_and_machine_requests(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account(); stranger, other = account()
    file = create(who); internal = create(who, "Internal.txt", "context")
    url = endpoint("file", file["id"])
    assert owner.post(url, json={"email":recipient["email"],"revision":2}).status_code == 409
    assert stranger.post(url, json={"email":recipient["email"],"revision":1}).status_code == 404
    assert owner.post(endpoint("file",internal["id"]), json={"email":recipient["email"],"revision":1}).status_code == 404
    assert owner.post(url, json={"email":who["email"],"revision":1}).status_code == 400
    assert owner.post(url, json={"email":"unknown@test.invalid","revision":1}).status_code == 400
    assert owner.post(url, json={"email":recipient["email"],"revision":1,"role":"manager"}).status_code == 422
    desktop, _ = paired(owner, ["drive"])
    assert desktop.post(url, json={"email":recipient["email"],"revision":1}).status_code == 403
    first = grant(owner, file, recipient)
    assert grant(owner, file, recipient)["id"] == first["id"]
    second = grant(owner, file, other)
    assert [m["recipient"]["id"] for m in reader.get(url).json()["members"]] == [str(recipient["id"])]
    assert reader.delete(url+"/"+first["id"], params={"revision":1}).status_code == 403
    assert owner.delete(url+"/"+str(uuid4()), params={"revision":1}).status_code == 409
    assert owner.delete(url+"/"+first["id"], params={"revision":1}).status_code == 200
    renewed = grant(owner, file, recipient)
    assert renewed["id"] != first["id"]
    assert owner.delete(url+"/"+first["id"], params={"revision":1}).status_code == 409
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 200


@pytest.mark.parametrize("role",["reader","editor"])
def test_native_cursor_and_open_download_lose_revoked_access(monkeypatch, tmp_path, isolated_database, role):
    import io
    from server import files
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account()
    desktop, _ = paired(reader, ["drive"])
    file = create(who)
    cursor = desktop.get("/bridge/drive/inventory").json()["cursor"]
    share = grant(owner,file,recipient,role=role)
    assert desktop.get("/bridge/drive/changes",params={"cursor":cursor}).status_code == 409
    assert desktop.get("/bridge/drive/inventory").json()["items"][0]["id"] == str(file["id"])
    source = io.BytesIO(b"Shared content")
    def revoke_after_open(identity):
        assert identity == file["id"]
        assert owner.delete(endpoint("file",file["id"])+"/"+share["id"],params={"revision":1}).status_code == 200
        return source
    monkeypatch.setattr(files,"open_content",revoke_after_open)
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 404
    assert source.closed
    assert desktop.get("/bridge/drive/inventory").json()["items"] == []


def test_share_follows_versions_without_revealing_app_data(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account()
    first = create(who); share = grant(owner,first,recipient)
    second = immutable_file(uuid4(),DataOwner(who['id']),who,"Next.txt",b"New content")
    with connection() as db:
        db.execute("UPDATE files SET current=false WHERE id=%s", (first["id"],))
        db.execute("UPDATE files SET family=%s,version=2,name='Shared.txt' WHERE id=%s", (first["family"],second["id"]))
    assert reader.get(f"/api/files/{second['id']}/content").content == b"New content"
    assert len(reader.get(f"/api/files/{second['id']}/versions").json()) == 2
    assert owner.delete(endpoint("file",second["id"])+"/"+share["id"],params={"revision":1}).status_code == 200
    assert reader.get(f"/api/files/{first['id']}/content").status_code == 404
    assert reader.get(f"/api/files/{second['id']}/versions").status_code == 404


def test_shared_files_feed_only_private_answers_and_recheck_device_rights(monkeypatch, tmp_path, isolated_database, drive_tools):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account(); _, other = account()
    _, device = paired(reader, ["drive", "tasks", "artifacts"])
    file = create(who); create(who, "Hidden.txt")
    share = grant(owner,file,recipient)
    personal_task = task = drive_task(reader, recipient, device["id"])
    for name in ("lumen_drive_search","lumen_files_search"):
        assert [row["id"] for row in drive_invoke(task,name,{})] == [str(file["id"])]
    result = document_invoke(task,"lumen_files_read",{"id":str(file["id"])},uuid4())
    assert "Shared content" in result["text"] and result["evidence"]["file_id"] == str(file["id"])
    assert len(drive_invoke(task,"lumen_files_versions",{"id":str(file["id"])})) == 1
    # Sharing a result with a second person must not inherit the first person's grant.
    from test_account_sync import share as shared_project
    shared=shared_project(recipient,other)
    task=drive_task(reader, recipient, device['id'], shared)
    assert drive_invoke(task,"lumen_files_search",{}) == []
    with pytest.raises(HTTPException) as denied:
        document_invoke(task,"lumen_files_read",{"id":str(file["id"])},uuid4())
    assert denied.value.status_code == 403
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,other['id']))
        task=personal_task
        db.execute("UPDATE devices SET capabilities=ARRAY['tasks','artifacts']::text[] WHERE id=%s", (UUID(device["id"]),))
    with pytest.raises(HTTPException) as denied:
        document_invoke(task,"lumen_files_read",{"id":str(file["id"])},uuid4())
    assert denied.value.status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=ARRAY['tasks','artifacts','drive']::text[] WHERE id=%s", (UUID(device["id"]),))
    assert owner.delete(endpoint("file",file["id"])+"/"+share["id"],params={"revision":1}).status_code == 200
    assert drive_invoke(task,"lumen_drive_search",{}) == []
    with pytest.raises(HTTPException):
        document_invoke(task,"lumen_files_read",{"id":str(file["id"])},uuid4())


def test_inactive_recipient_cannot_be_added_or_keep_session(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, who = account(); reader, recipient = account()
    file = create(who)
    grant(owner,file,recipient)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (recipient["id"],))
    assert reader.get(f"/api/files/{file['id']}/content").status_code == 401
    assert owner.post(endpoint("file",file["id"]),json={"email":recipient["email"],"revision":1}).status_code == 400


def test_editor_file_can_change_versions_but_not_unshared_targets(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    owner, who = account(); editor, recipient = account()
    file=create(who); hidden=create(who,"Hidden.txt")
    url=endpoint("file",file["id"])
    shared=owner.post(url,json={"email":recipient["email"],"revision":1,"role":"editor"})
    assert shared.status_code==200,shared.text
    assert editor.get(f"/api/files/{file['id']}").json()["can_write"]
    changed=editor.patch(f"/api/files/{file['id']}",json={"revision":1,"name":"Renamed.txt","folder_id":None})
    assert changed.status_code==200,changed.text
    assert owner.get(f"/api/files/{file['id']}").json()["name"]=="Renamed.txt"
    replaced=editor.post("/api/files",data={"replaces":str(file["id"]),"expected_revision":2},files={"file":("Renamed.txt",b"Edited body","text/plain")})
    assert replaced.status_code==200,replaced.text
    current=replaced.json()
    assert owner.get(f"/api/files/{current['id']}/content").content==b"Edited body"
    assert editor.get(f"/api/files/{hidden['id']}").status_code==404
    assert editor.post("/api/files",files={"file":("Own.txt",b"own","text/plain")}).status_code==200
    # Downgrade changes the grant identity and stops writes; reading is retained.
    downgraded=owner.post(endpoint("file",current["id"]),json={"email":recipient["email"],"revision":current["revision"],"role":"reader","share_id":shared.json()["id"]})
    assert downgraded.status_code==200 and downgraded.json()["id"]!=shared.json()["id"]
    assert editor.patch(f"/api/files/{current['id']}",json={"revision":current["revision"],"name":"Denied.txt"}).status_code==403
    assert editor.get(f"/api/files/{current['id']}/content").content==b"Edited body"


def test_editor_folder_can_add_and_edit_only_its_subtree(monkeypatch,tmp_path,isolated_database):
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    owner, who=account(); editor, recipient=account()
    private=owner.post("/api/file-folders",json={"name":"Private"}).json()
    shared=owner.post("/api/file-folders",json={"name":"Shared","parent_id":private["id"]}).json()
    url=endpoint("folder",shared["id"])
    response=owner.post(url,json={"email":recipient["email"],"revision":1,"role":"editor"})
    assert response.status_code==200,response.text
    rename=editor.patch("/api/file-folders/"+shared["id"],json={"revision":1,"name":"Team","parent_id":private["id"]})
    assert rename.status_code==200,rename.text
    child=editor.post("/api/file-folders",json={"name":"Child","parent_id":shared["id"]})
    assert child.status_code==200,child.text
    item=editor.post("/api/files",data={"folder":child.json()["id"]},files={"file":("Team.txt",b"Team body","text/plain")})
    assert item.status_code==200,item.text
    row=item.json()
    assert owner.get(f"/api/files/{row['id']}/content").content==b"Team body"
    move=editor.patch(f"/api/files/{row['id']}",json={"revision":1,"name":"Escape.txt","folder_id":private["id"]})
    assert move.status_code in (403,404),move.text
    assert editor.patch(f"/api/files/{row['id']}",json={"revision":1,"name":"Escape.txt","folder_id":None}).status_code==403
    assert editor.post(endpoint("folder",shared["id"]),json={"email":who["email"],"revision":2,"role":"editor"}).status_code==403
    revoked=owner.post(url,json={"email":recipient["email"],"revision":2,"role":"reader","share_id":response.json()["id"]})
    assert revoked.status_code==200,revoked.text
    assert editor.post("/api/file-folders",json={"name":"Denied","parent_id":shared["id"]}).status_code==403
    assert editor.get(f"/api/files/{row['id']}/content").status_code==200


def test_editor_resumable_upload_rechecks_downgrade(monkeypatch,tmp_path,isolated_database):
    import hashlib
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    owner,who=account(); editor,recipient=account()
    folder=owner.post("/api/file-folders",json={"name":"Team"}).json()
    share=grant(owner,folder,recipient,"folder","editor")
    data=b"Team file";body={"name":"Team.txt","mime":"text/plain","folder":folder["id"],"size":len(data),"sha256":hashlib.sha256(data).hexdigest()}
    def begin(name):
        response=editor.post("/api/drive/uploads/"+str(uuid4()),json={**body,"name":name})
        assert response.status_code==200,response.text
        return "/api/drive/uploads/"+response.json()["id"]
    path=begin("Team.txt")
    assert editor.put(path,params={"offset":0},content=data,headers={"Content-Type":"application/octet-stream"}).status_code==200
    finished=editor.post(path+"/finish")
    assert finished.status_code==200,finished.text
    assert owner.get("/api/files/"+finished.json()["id"]+"/content").content==data
    path=begin("Not published.txt")
    assert editor.put(path,params={"offset":0},content=data,headers={"Content-Type":"application/octet-stream"}).status_code==200
    stale=owner.post(endpoint("folder",folder["id"]),json={"email":recipient["email"],"revision":1,"role":"reader"})
    assert stale.status_code==409
    downgraded=owner.post(endpoint("folder",folder["id"]),json={"email":recipient["email"],"revision":1,"role":"reader","share_id":share["id"]})
    assert downgraded.status_code==200,downgraded.text
    assert editor.post(path+"/finish").status_code==403
    assert editor.put(path,params={"offset":len(data)},content=b"x").status_code==403
    assert owner.delete(path).status_code==404
    assert editor.delete(path).status_code==200
    assert not any(f["name"]=="Not published.txt" for f in owner.get("/api/drive/inventory").json()["items"])


@pytest.mark.parametrize('role',['reader','editor'])
def test_revocation_stops_an_already_streaming_download(monkeypatch,tmp_path,isolated_database,role):
    import asyncio,io
    from server import files
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,who=account();_,recipient=account()
    data=b'current grant '*30000
    file=immutable_file(uuid4(),DataOwner(who['id']),who,'Large.txt',data,mime='text/plain')
    share=grant(owner,file,recipient,role=role)
    source=io.BytesIO(data);monkeypatch.setattr(files,'open_content',lambda _:source)
    response=files._download(file['id'],False,recipient,None)
    async def consume():
        assert len(await anext(response.body_iterator))==128*1024
        assert owner.delete(endpoint('file',file['id'])+'/'+share['id'],params={'revision':1}).status_code==200
        with pytest.raises(HTTPException) as denied:
            await anext(response.body_iterator)
        assert denied.value.status_code==404
    asyncio.run(consume())
    assert source.closed


def test_editor_upload_counts_hidden_owner_files_towards_quota(monkeypatch,tmp_path,isolated_database):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path));monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES','100')
    owner,who=account();editor,recipient=account()
    private=create(who,'Private.txt')
    with connection() as db:db.execute('UPDATE files SET size=95 WHERE id=%s',(private['id'],))
    folder=owner.post('/api/file-folders',json={'name':'Shared'}).json()
    grant(owner,folder,recipient,'folder','editor')
    denied=editor.post('/api/files',data={'folder':folder['id']},files={'file':('Too much.txt',b'1234567890','text/plain')})
    assert denied.status_code==413,denied.text
    assert editor.get('/api/drive/inventory').json()['items']==[]
    assert not any(f['name']=='Too much.txt' for f in owner.get('/api/drive/inventory').json()['items'])
