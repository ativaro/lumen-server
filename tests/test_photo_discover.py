from photo_fixtures import private_owner
from photo_fixtures import shared_library, revoke
from uuid import uuid4
import pytest
from test_auth import account
from test_photos import upload
from database import connection
from native_worker import execute
from photo_fixtures import analysis_runtime


def result(value=0):
    return {
        "faces": [{"box": [0.1, 0.1, 0.2, 0.2], "embedding": [value] * 128}],
        "categories": [{"category": "landscape", "confidence": 0.8}],
    }


def run(client, photo):
    response = client.post("/api/photos/discover/analyze/" + photo["id"], json={"request_id": str(uuid4())})
    assert response.status_code == 200, response.text
    task = response.json()
    execute(task["id"])
    done = client.get("/api/tasks/" + task["id"]).json()
    assert done["state"] == "completed", done
    return done


@pytest.fixture
def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    analysis_runtime(monkeypatch, tmp_path, result())




def test_merge_is_revision_bound_scoped_and_reader_cannot_analyze(setup, monkeypatch, tmp_path):
    owner, user = account()
    reader, person = account()
    data_owner = shared_library(owner, person)
    a = upload(owner, data_owner)
    b = upload(owner, data_owner, "B.png")
    run(owner, a)
    analysis_runtime(monkeypatch, tmp_path, result(1))
    run(owner, b)
    people = owner.get("/api/photos/discover/people", params={}).json()["items"]
    assert len(people) == 2
    x, y = people
    body = {"target": y["id"], "revision": x["revision"], "target_revision": y["revision"]}
    assert (
        reader.post("/api/photos/discover/analyze/" + a["id"], json={"request_id": str(uuid4())}).status_code
        == 403
    )
    assert reader.post("/api/photos/discover/people/" + x["id"] + "/merge", json=body).status_code == 403
    assert (
        owner.post(
            "/api/photos/discover/people/" + x["id"] + "/merge", json={**body, "target_revision": 999}
        ).status_code
        == 409
    )
    owner.post("/api/photos/discover/people/" + x["id"] + "/merge", json=body).raise_for_status()
    people = owner.get("/api/photos/discover/people", params={}).json()["items"]
    assert len(people) == 1 and people[0]["count"] == 2
    revoke(data_owner, person)
    assert reader.get("/api/photos/discover/people").json()["items"] == []


def test_cancelled_generation_and_changed_original_cannot_publish(setup, monkeypatch, tmp_path):
    from photo_fixtures import while_decoding
    from test_photos import start

    owner, user = account()
    a = upload(owner, private_owner(user))
    execute(start(owner, a).json()["id"])
    task = owner.post("/api/photos/discover/analyze/" + a["id"], json={"request_id": str(uuid4())}).json()
    while_decoding(monkeypatch, tmp_path, task["id"], stage="analysis",
                   action=lambda: owner.post("/api/tasks/" + task["id"] + "/cancel").raise_for_status())
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert owner.get("/api/photos/discover/photo/" + a["id"]).json()["analysis"] is None
    task = owner.post("/api/photos/discover/analyze/" + a["id"], json={"request_id": str(uuid4())}).json()
    # The photo is moved to the trash while it is being analysed.
    while_decoding(monkeypatch, tmp_path, task["id"], stage="analysis", action=lambda: owner.patch(
        "/api/files/" + a["id"],
        json={"name": a["name"], "folder_id": None, "revision": a["revision"], "trashed": True},
    ).raise_for_status())
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s", (a["id"],)).fetchone()




def test_real_models_through_fenced_queue(monkeypatch, tmp_path):
    """The real `lumen-photo-ai` with its models (LUMEN_PHOTO_AI_BIN, LUMEN_ONNX_RUNTIME, LUMEN_PHOTO_MODELS) on the
    NASA pictures of tests/fixtures/photo-faces: three faces, and one of the three again in a portrait."""
    import os
    from pathlib import Path
    from test_photos import configure

    if os.getenv("LUMEN_TEST_PHOTO_ANALYSIS_MODELS") != "1":
        pytest.skip("Explicit isolated local-model qualification required")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    folder = configure(owner, private_owner(user))

    def analysed(name, source):
        data = (Path("tests/fixtures/photo-faces") / source).read_bytes()
        response = owner.post("/api/files", data={"folder": folder}, files={"file": (name, data, "image/jpeg")})
        assert response.status_code == 200, response.text
        run(owner, response.json())
        assert owner.get("/api/files/" + response.json()["id"] + "/content").content == data
        return response.json()

    a = analysed("Crew.jpg", "apollo-11-crew.jpg")
    assert owner.get("/api/photos/" + a["id"]).json()["ready"]
    annotations = owner.get("/api/photos/discover/photo/" + a["id"]).json()
    assert len(annotations["faces"]) == 3
    assert all(len(f["box"]) == 4 for f in annotations["faces"])
    assert isinstance(annotations["analysis"]["categories"], list)
    # The same picture again groups the three people without joining co-occurring faces.
    analysed("Same crew.jpg", "apollo-11-crew.jpg")
    people = owner.get("/api/photos/discover/people", params={}).json()["items"]
    assert len(people) == 3 and all(p["count"] == 2 for p in people)
    # A portrait of one of them joins his group and no other.
    portrait = analysed("Portrait.jpg", "armstrong-portrait.jpg")
    assert len(owner.get("/api/photos/discover/photo/" + portrait["id"]).json()["faces"]) == 1
    people = owner.get("/api/photos/discover/people", params={}).json()["items"]
    assert sorted(p["count"] for p in people) == [2, 2, 3]
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_real_local_analysis_of_synthetic_image(monkeypatch, tmp_path):
    import os
    if os.getenv("LUMEN_TEST_PHOTO_ANALYSIS_MODELS") != "1":
        pytest.skip("Explicit isolated local-model qualification required")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = upload(owner, private_owner(user), "Synthetic plain field.png")
    original = owner.get("/api/files/" + source["id"] + "/content").content
    completed = run(owner, source)
    annotations = owner.get("/api/photos/discover/photo/" + source["id"]).json()
    assert annotations["faces"] == []
    assert isinstance(annotations["analysis"]["categories"], list)
    assert owner.get("/api/files/" + source["id"] + "/content").content == original
    assert completed["state"] == "completed"
    assert not list((tmp_path / "photo-jobs").iterdir())


def test_analysis_cancellation_terminates_child_and_removes_plaintext(monkeypatch, tmp_path):
    import time
    from pathlib import Path
    from photo_fixtures import while_decoding
    from test_photos import start

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    photo = upload(owner, private_owner(user))
    preview = start(owner, photo).json()
    execute(preview["id"])
    analysis_runtime(monkeypatch, tmp_path)
    task = owner.post("/api/photos/discover/analyze/" + photo["id"], json={"request_id": str(uuid4())}).json()
    child = while_decoding(monkeypatch, tmp_path, task["id"], stage="analysis",
                           action=lambda: owner.post("/api/tasks/" + task["id"] + "/cancel").raise_for_status())
    # The runtime dies with its codec, whether or not it protected itself.
    deadline = time.monotonic() + 5
    while True:
        try:
            if Path(f"/proc/{child}/stat").read_text().split()[2] == "Z":
                break
        except (FileNotFoundError, ProcessLookupError):  # gone, also between open and read
            break
        assert time.monotonic() < deadline, "The analysis runtime survived its cancelled task"
        time.sleep(0.05)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert owner.get("/api/photos/discover/photo/" + photo["id"]).json()["analysis"] is None
    assert not list((tmp_path / "photo-jobs").glob("*"))
