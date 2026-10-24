from test_auth import account


def test_organize_files_preserves_versions_and_isolates_access(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, u = account()
    reader, r = account()
    stranger, other = account()
    folder = owner.post("/api/file-folders", json={"name": "Studio"}).json()
    foreign = stranger.post("/api/file-folders", json={"name": "Private"}).json()
    owner.post('/api/drive/shares/folder/'+folder['id'], json={'email':r['email'], 'revision':folder['revision'], 'role':'reader'}).raise_for_status()

    def upload(name="first.txt", content=b"first", **values):
        return owner.post(
            "/api/files", data=values, files={"file": (name, content, "text/plain")}
        )

    def edit(row, **values):
        return owner.patch(
            "/api/files/" + row["id"],
            json={
                "name": row["name"],
                "revision": row["revision"],
                "folder_id": row["folder_id"],
                "trashed": row["trashed"],
                **values,
            },
        )

    first = upload().json()
    second = upload(content=b"second", replaces=first["id"]).json()
    moved = edit(second, name="renamed.txt", folder_id=folder["id"])
    assert moved.status_code == 200
    assert edit(second, name="stale.txt").status_code == 409
    moved = moved.json()
    assert reader.get('/api/files/'+moved['id']+'/content').content == b'second'
    assert {'data_owner','owner_user_id','owner_project_id'}.isdisjoint(moved)
    from server.files import search, list_folders
    assert [str(row['id']) for row in search(u,'renamed',destination=u['data_owner'])] == [moved['id']]
    assert [str(row['id']) for row in list_folders(u,destination=u['data_owner'])] == [folder['id']]
    assert owner.get('/api/files',params={'destination':True,'folder':folder['id']}).json()[0]['id'] == moved['id']
    assert edit(moved, folder_id=foreign["id"]).status_code == 404
    assert (
        reader.patch(
            "/api/files/" + moved["id"], json={"name": "bad.txt", "revision": moved["revision"]}
        ).status_code
        == 403
    )
    assert stranger.put("/api/files/" + moved["id"] + "/favorite", json={"favorite": True}).status_code == 404
    assert reader.put("/api/files/" + moved["id"] + "/favorite", json={"favorite": True}).status_code == 200
    assert reader.get("/api/files").json()[0]["favorite"] is True
    assert owner.get("/api/files").json()[0]["favorite"] is False
    restored = owner.post(
        "/api/files/" + first["id"] + "/restore", params={"replaces": moved["id"]}, json={}
    ).json()
    assert restored["name"] == "renamed.txt" and restored["folder_id"] == folder["id"]
    assert owner.get("/api/files/" + restored["id"] + "/content").content == b"first"
    trashed = edit(restored, trashed=True).json()
    assert owner.get("/api/files").json() == []
    assert len(owner.get("/api/files", params={"trash": True}).json()) == 1
    replacement = upload("renamed.txt", folder=folder["id"]).json()
    assert edit(trashed, trashed=False).status_code == 409
    assert edit(trashed, trashed=False, name="recovered.txt").status_code == 200
    assert len(owner.get("/api/files/" + trashed["id"] + "/versions").json()) == 3
    assert owner.get("/api/files/" + trashed["id"] + "/activity").json()
    assert stranger.get("/api/files/" + trashed["id"] + "/activity").status_code == 404
    assert owner.get("/api/files-storage").json()["used"] == 21
    assert [row['id'] for row in stranger.get("/api/file-folders").json()] == [foreign['id']]
    assert upload(folder=foreign["id"]).status_code == 404
    assert edit(replacement, name="../bad").status_code == 422


def test_individual_grant_is_held_by_a_real_file_consumer_until_its_transaction_finishes(isolated_database, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import UUID
    from server.db import connection
    from server.files import _consumer_file
    from test_immutable_file_publication import wait_blocked

    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();reader,person=account()
    file=owner.post('/api/files',files={'file':('Granted.txt',b'Only this file','text/plain')}).json()
    path='/api/drive/shares/file/'+file['id']
    grant=owner.post(path,json={'email':person['email'],'revision':file['revision'],'role':'reader'}).json()
    assert reader.get('/api/files/'+file['id']+'/content').content == b'Only this file'
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(person['id']) as db:
            row=_consumer_file(db,UUID(file['id']),person)
            assert row['data_owner'] == user['data_owner']
            attempt=pool.submit(owner.delete,path+'/'+grant['id'],params={'revision':file['revision']})
            assert 'pg_advisory_xact_lock' in wait_blocked(db.info.backend_pid,attempt)
            assert not attempt.done()
        assert attempt.result(timeout=5).status_code == 200
    assert reader.get('/api/files/'+file['id']+'/content').status_code == 404
