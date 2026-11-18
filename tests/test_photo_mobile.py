"""Native mobile Photos jobs retain both area grants and their eligible source."""
from photo_fixtures import private_owner
from uuid import uuid4
import pytest
from test_mobile_scopes import paired_mobile
from test_photos import upload, configure, png
from test_photo_formats import make_still
from native_worker import execute
def grants(owner, device, areas):
    path = f"/api/devices/{device}/data-access"
    response = owner.put(path, json={"areas": areas, "revision": owner.get(path).json()["revision"]})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("extension", ["png", "heic"])
def test_native_mobile_edits_and_ocr_use_only_photos_and_tasks(monkeypatch, tmp_path, extension):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, mobile, device = paired_mobile()
    grants(owner, device, ["photos", "tasks"])
    if extension == "png":
        source = upload(owner, private_owner(user))
    else:
        folder = configure(owner, private_owner(user))
        fixture = tmp_path / "phone.heic"
        make_still(fixture, "HEIF")
        response = owner.post("/api/files", data={"folder": folder, "photos": "true"},
                              files={"file": ("phone.heic", fixture.read_bytes(), "image/heic")})
        assert response.status_code == 200, response.text
        source = response.json()
    route = f"/api/photos/{source['id']}"
    started = {}
    for suffix, extra in (("variants", {"recipe": {"rotation": 1}}), ("text", {})):
        body = {"request_id": str(uuid4()), **extra}
        response = mobile.post(route + "/" + suffix, json=body)
        assert response.status_code == 200, response.text
        task = response.json()
        assert task["tool_device_id"] == device and task["tools_enabled"] is False
        assert mobile.post(route + "/" + suffix, json=body).json()["id"] == task["id"]
        execute(task["id"])
        read = mobile.get("/api/tasks/" + task["id"])
        assert read.status_code == 200, read.text
        assert read.json()["state"] == "completed", read.json()
        started[suffix] = task["id"]
    # The variant history is not part of the mobile Photos scope; the edit task is known from its start.
    assert mobile.get(route + "/variants").status_code == 403
    edit_task = started["variants"]
    for areas in (["tasks"], ["photos"]):
        grants(owner, device, areas)
        assert mobile.post(route + "/variants", json={"request_id": str(uuid4()), "recipe": {}}).status_code == 403
        for suffix in ("", "/history", "/tools"):
            assert mobile.get("/api/tasks/" + edit_task + suffix).status_code == 403
    grants(owner, device, ["tasks"])
    assert all(row["id"] != edit_task for row in mobile.get("/api/tasks").json())
    grants(owner, device, ["photos", "tasks"])
    trashed = owner.post("/api/photos/organize", json={"action": "trash", "files": [{"id": source["id"], "revision": source["revision"]}]})
    assert trashed.status_code == 200, trashed.text
    assert mobile.get("/api/tasks/" + edit_task).status_code in (403, 404)
    assert owner.delete("/api/auth/mobile/sessions/" + device).status_code == 200
    assert mobile.get("/api/tasks/" + edit_task).status_code == 401


def test_native_photo_jobs_reject_remote_targets_mixed_context_and_nonphoto_sources(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    grants(owner, device, ["photos", "tasks"])
    source = upload(owner, private_owner(user))
    base = {"kind": "photo_edit", "prompt": "Edit photo", "media_file": source["id"], "photo_recipe": {}}
    for extra in ({"target": str(uuid4())}, {"context_ids": [str(uuid4())]},
                  {"attachments": [{"id": source["id"], "kind": "file", "mode": "reference", "revision": source["version"]}]},
                  {"model": "openai/example"}, {"service_ids": [str(uuid4())]}, {"media_file": None}):
        response = mobile.post("/api/tasks", json={**base, **extra, "idempotency_key": str(uuid4())})
        assert response.status_code in (400, 403), response.text
    outside = owner.post("/api/files", files={"file": ("outside.png", png(), "image/png")}).json()
    assert mobile.post(f"/api/photos/{outside['id']}/variants", json={"request_id": str(uuid4()), "recipe": {}}).status_code == 404


def test_native_mobile_ocr_note_needs_photos_notes_and_tasks(monkeypatch, tmp_path):
    from uuid import uuid5
    from database import connection
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    source = upload(owner, private_owner(user))
    task = uuid4()
    with connection() as db:
        db.execute("""INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,state,result,media_file,
            idempotency_key,request_hash,conversation_id)
            VALUES(%s,%s,%s,'OCR','OCR','photo_ocr','completed','synthetic text',%s,%s,%s,%s)""",
                   (task, private_owner(user), user["id"], source["id"], str(uuid4()), "a" * 64, task))
    route = f"/api/photos/text/{task}/note"
    body = {"request_id": str(uuid4()), "title": "Mobile", "text": "synthetic text"}
    grants(owner, device, ["photos", "tasks"])
    denied = mobile.post(route, json=body)
    assert denied.status_code == 403 and denied.json()["detail"] == "Diese Gerätefähigkeit ist nicht freigegeben.", denied.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM documents WHERE id=%s", (uuid5(task, body["request_id"]),)).fetchone()
    grants(owner, device, ["photos", "notes", "tasks"])
    saved = mobile.post(route, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["id"] == str(uuid5(task, body["request_id"])) and saved.json()["title"] == "Mobile"
    assert mobile.post(route, json=body).json()["id"] == saved.json()["id"]
