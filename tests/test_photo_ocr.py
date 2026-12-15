from photo_fixtures import private_owner
from pathlib import Path
from uuid import uuid4
import shutil
import pytest
from test_auth import account
from test_photos import upload
from database import connection
from native_worker import execute
def test_real_ocr_and_reviewed_wissen_copy(monkeypatch, tmp_path):
    if not shutil.which("tesseract"):
        pytest.skip("Tesseract with German/English data required")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    other, _ = account()
    image = Path("tests/fixtures/photo-ocr.png").read_bytes()
    source = upload(client, private_owner(user), data=image)
    route = f"/api/photos/{source['id']}/text"
    assert other.post(route, json={"request_id": str(uuid4())}).status_code == 404
    body = {"request_id": str(uuid4())}
    response = client.post(route, json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    assert client.post(route, json=body).json()["id"] == task["id"]
    execute(task["id"])
    task = client.get("/api/tasks/" + task["id"]).json()
    assert task["state"] == "completed", task
    assert "Lumen Workshop" in task["result"] and "12. Oktober 2026" in task["result"]
    assert client.get(route).json()["id"] == task["id"]
    assert client.post(route, json=body).json()["result"] == task["result"]
    assert client.get("/api/documents", params={}).json() == []
    copy = {
        "request_id": str(uuid4()),
        "title": "Geprüfter Workshop",
        "text": "Von Hand korrigierter Termin: 13. Oktober 2026.",
        "collection": "Fotos",
        "ai_allowed": True,
    }
    endpoint = f"/api/photos/text/{task['id']}/note"
    assert other.post(endpoint, json=copy).status_code == 404
    response = client.post(endpoint, json=copy)
    assert response.status_code == 200, response.text
    note = response.json()
    assert note["ai_allowed"] is False and note["ai_override"] is False
    # The text stood in an editable field and she saved what she saw (here corrected by hand): hers, unlike a note the server copies.
    assert note["holds_foreign"] is False
    assert note["collection"] == "Fotos" and note["updated"]
    assert (
        "13. Oktober 2026" in note["body"]
        and source["id"] in note["body"]
        and "Lokal erkannt am:" in note["body"]
    )
    assert client.post(endpoint, json=copy).json()["id"] == note["id"]
    assert client.post(endpoint, json={**copy, "text": "andere Fassung"}).status_code == 409
    assert client.get("/api/files/" + source["id"] + "/content").content == image
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_ocr_cannot_publish_or_copy_a_revoked_photo(monkeypatch, tmp_path):
    if not shutil.which("tesseract"):
        pytest.skip("Tesseract with German/English data required")
    from photo_fixtures import while_decoding

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user), data=Path("tests/fixtures/photo-ocr.png").read_bytes())
    task = client.post(f"/api/photos/{source['id']}/text", json={"request_id": str(uuid4())}).json()
    def revoke():
        with connection() as db:
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))

    # The photo is withdrawn while its text is still being prepared.
    while_decoding(monkeypatch, tmp_path, task["id"], revoke)
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (source["id"],)).fetchone()
    assert (
        client.post(
            f"/api/photos/text/{task['id']}/note",
            json={"request_id": str(uuid4()), "title": "Fail", "text": "No"},
        ).status_code
        == 404
    )
