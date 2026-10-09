from pathlib import Path
from uuid import uuid4
import struct
import zlib
from test_auth import account
from test_photos import upload
from server.db import connection
from server.worker import execute


def annotated_image(number):
    image = Path("tests/fixtures/photo-ocr.png").read_bytes()
    payload = b"tEXtComment\x00" + str(number).encode()
    chunk = struct.pack(">I", len(payload) - 4) + payload + struct.pack(">I", zlib.crc32(payload))
    return image[:-12] + chunk + image[-12:]


def test_local_comparison_preparation_is_bounded_idempotent_and_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    other, outsider = account()
    workspace = str(user["workspace_id"])
    photos = [upload(client, workspace, f"frame-{n}.png", data=annotated_image(n)) for n in range(12)]
    source = photos[-1]
    route = "/api/photos/" + source["id"] + "/similar"
    assert client.get(route).json()["prepared"] is False
    assert other.get(route).status_code == 404
    assert (
        other.post(
            "/api/photos/comparisons", params={"workspace": workspace}, json={"request_id": str(uuid4())}
        ).status_code
        == 403
    )
    assert client.get("/api/photos/comparisons", params={"workspace": workspace}).json()["missing"] == 12
    body = {"request_id": str(uuid4())}
    response = client.post("/api/photos/comparisons", params={"workspace": workspace}, json=body)
    assert response.status_code == 200, response.text
    tasks = response.json()
    assert len(tasks) == 10
    for task in tasks:
        execute(task["id"])
    # Lost-response replay must return the original batch, not prepare the remaining files.
    replay = client.post("/api/photos/comparisons", params={"workspace": workspace}, json=body).json()
    assert {t["id"] for t in replay} == {t["id"] for t in tasks}
    assert all(t["state"] == "completed" for t in replay), replay
    assert client.get("/api/photos/comparisons", params={"workspace": workspace}).json()["missing"] == 2
    result = client.get(route).json()
    assert result["prepared"] and result["comparable"] and len(result["items"]) == 9, result
    assert all(p["difference"] == 0 and p["workspace_id"] == workspace for p in result["items"])
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (result["items"][0]["id"],))
        db.execute("UPDATE files SET current=false WHERE id=%s", (result["items"][1]["id"],))
    assert len(client.get(route).json()["items"]) == 7
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
    assert client.get(route).status_code == 404
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_failed_preparation_does_not_starve_older_valid_photos(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    workspace = str(user["workspace_id"])
    valid = upload(client, workspace, "older-valid.png", data=annotated_image(20))
    for n in range(10):
        upload(client, workspace, f"broken-{n}.png", data=b"broken png")

    def prepare():
        response = client.post(
            "/api/photos/comparisons", params={"workspace": workspace}, json={"request_id": str(uuid4())}
        )
        assert response.status_code == 200, response.text
        return response.json()

    first = prepare()
    assert len(first) == 10
    for task in first:
        execute(task["id"])
    assert all(client.get("/api/tasks/" + t["id"]).json()["state"] == "failed" for t in first)
    second = prepare()
    assert len(second) == 1 and second[0]["media_file"] == valid["id"]
    execute(second[0]["id"])
    assert prepare() == []
    stats = client.get("/api/photos/comparisons", params={"workspace": workspace}).json()
    assert stats == {"total": 11, "missing": 10, "attempted": 10}
