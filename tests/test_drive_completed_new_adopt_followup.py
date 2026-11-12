"""R4 regression for an original upload completed before another device's move."""

from uuid import uuid4
import hashlib
import pytest
from test_project_sync import paired
from test_drive_binding_migration import setup, plan, preview, apply, upload_body, ok, BASE, historical_stage, resume


def prepare(monkeypatch, tmp_path):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, second_device = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    request = str(uuid4())
    original = upload_body(user)
    session = historical_stage(user, second_device, request, original)
    assert apply(a, body, view).status_code == 409
    resumed = {**body, 'uploads': [dict(request_id=request, transfer_id=session['id'], body=original)]}
    resume(b, resumed, preview(b, resumed), session['id'])
    ok(b.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    ok(apply(a, body, preview(a, body)))
    adopted = {**body, "new_name": None, "adopt": True, "uploads": [dict(request_id=request, body=original)]}
    return owner, user, a, b, file, saved, adopted, request, original


def test_completed_new_upload_adopt_is_explicit_and_third_device_blocks_moves(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, b, file, saved, body, request, original = prepare(monkeypatch, tmp_path)
    view = preview(b, body)
    assert view["moving"] == {"files": [saved["id"]], "folders": []}
    before = {r["id"]: r for r in b.get("/bridge/drive/inventory").json()["items"]}
    c, _ = paired(owner, ["drive"])
    pending = {
        k: v
        for k, v in upload_body(user, replaces=saved["id"], revision=saved["revision"]).items()
        if k != "workspace"
    }
    session = ok(c.post("/bridge/drive/uploads/" + str(uuid4()), json=pending))
    assert apply(b, body, view).status_code == 409
    assert b.post(BASE + "/preview", json=body).status_code == 409
    ok(c.delete("/bridge/drive/uploads/" + session["id"]))
    identity = str(uuid4())
    view = preview(b, body)
    result = ok(apply(b, body, view, identity))
    assert [r["id"] for r in result["files"]] == [saved["id"]]
    assert ok(apply(b, body, view, identity)) == result
    after = {r["id"]: r for r in b.get("/bridge/drive/inventory").json()["items"]}
    assert after[file["id"]] == before[file["id"]]
    assert (
        after[saved["id"]]["folder_id"] == body["folder"] and after[saved["id"]]["family"] == saved["family"]
    )
    assert b.get("/bridge/drive/files/" + saved["id"] + "/content").content == b"queued"
    assert b.post("/bridge/drive/uploads/" + request, json=original).status_code == 422
    assert ok(b.get("/bridge/drive/uploads/" + saved["id"]))["completed"]
    assert ok(b.post("/bridge/drive/uploads/" + saved["id"] + "/finish"))["id"] == saved["id"]


@pytest.mark.parametrize("collision", ["file", "folder"])
def test_mixed_adopt_target_name_collision_preserves_originals(
    isolated_database, monkeypatch, tmp_path, collision
):
    owner, user, a, b, file, saved, body, request, original = prepare(monkeypatch, tmp_path)
    clean_view = preview(b, body)
    if collision == "file":
        current = next(r for r in a.get("/bridge/drive/inventory").json()["items"] if r["id"] == file["id"])
        ok(
            owner.patch(
                "/api/files/" + file["id"],
                json=dict(name=saved["name"], folder_id=body["folder"], revision=current["revision"]),
            )
        )
    else:
        folder = ok(
            a.post(
                "/bridge/drive/folders",
                json=dict(id=str(uuid4()), name=saved["name"], parent_id=body["folder"]),
            )
        )
        body["folders"] = [folder["id"]]
    before = b.get("/bridge/drive/inventory").json()["items"]
    assert apply(b, body, clean_view).status_code == 409
    assert b.post(BASE + "/preview", json=body).status_code == 409
    assert b.get("/bridge/drive/inventory").json()["items"] == before
    assert b.get("/bridge/drive/files/" + saved["id"] + "/content").content == b"queued"


def test_mixed_adopt_moves_known_root_subtree_and_preserves_target_and_cancel(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, b, file, saved, body, request, original = prepare(monkeypatch, tmp_path)
    existing = ok(
        a.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Existing", parent_id=body["folder"]))
    )
    root = ok(b.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Additional")))
    child = ok(
        b.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Child", parent_id=root["id"]))
    )
    nested = ok(
        b.post(
            "/bridge/drive/upload",
            data=dict(
                folder=child["id"], request_id=str(uuid4()), sha256=hashlib.sha256(b"nested").hexdigest()
            ),
            files={"file": ("nested.txt", b"nested", "text/plain")},
        )
    )
    body["folders"] = [root["id"]]
    # Unknown destination content must be named before it can be adopted.
    assert b.post(BASE + "/preview", json=body).status_code == 409
    body["folders"].append(existing["id"])
    view = preview(b, body)
    assert set(view["moving"]["folders"]) == {root["id"], child["id"]}
    assert set(view["moving"]["files"]) == {saved["id"], nested["id"]}
    before = b.get("/bridge/drive/inventory").json()
    cancelled = str(uuid4())
    assert ok(b.delete(BASE + "/" + cancelled)) == {"cancelled": True}
    assert apply(b, body, view, cancelled).status_code == 409
    assert b.get("/bridge/drive/inventory").json() == before
    result = ok(apply(b, body, view))
    assert [r["id"] for r in result["folders"]] == [root["id"]]
    after = b.get("/bridge/drive/inventory").json()
    dirs = {r["id"]: r for r in after["folders"]}
    old_dirs = {r["id"]: r for r in before["folders"]}
    assert dirs[existing["id"]] == old_dirs[existing["id"]]
    assert dirs[child["id"]] == old_dirs[child["id"]]
    assert dirs[root["id"]]["parent_id"] == body["folder"]
    old_files = {r["id"]: r for r in before["items"]}
    new_files = {r["id"]: r for r in after["items"]}
    assert new_files[file["id"]] == old_files[file["id"]]
    assert new_files[nested["id"]] == old_files[nested["id"]]
    assert b.get("/bridge/drive/files/" + nested["id"] + "/content").content == b"nested"
