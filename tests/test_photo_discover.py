from photo_fixtures import private_owner
from photo_fixtures import shared_library, revoke
from uuid import uuid4
import pytest
from test_auth import account
from test_photos import upload
from server.db import connection
from native_worker import execute
from server import photo_analysis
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


def test_discover_filters_corrections_retry_and_cross_account(setup, monkeypatch):
    owner, user = account()
    stranger, other = account()
    a = upload(owner, private_owner(user))
    b = upload(owner, private_owner(user), "Second.png")
    hidden = upload(stranger, private_owner(other))
    run(owner, a)
    run(owner, b)
    run(stranger, hidden)
    params = {}
    view = owner.get("/api/photos/discover", params=params).json()
    assert view["analyzed"] == 2 and view["pending"] == []
    assert next(c for c in view["categories"] if c["key"] == "landscape")["count"] == 2
    persons = owner.get("/api/photos/discover/people", params=params).json()["items"]
    assert len(persons) == 1 and persons[0]["count"] == 2
    person = persons[0]
    assert stranger.get("/api/photos/discover").json()["total"] == 1
    assert (
        stranger.patch(
            "/api/photos/discover/people/" + person["id"],
            json={"title": "Secret", "revision": person["revision"]},
        ).status_code
        == 404
    )
    for filter in ({"person": person["id"]}, {"category": "landscape"}):
        assert {p["id"] for p in owner.get("/api/photos", params={**params, **filter}).json()["items"]} == {
            a["id"],
            b["id"],
        }
    assert owner.get("/api/photos", params={**params, "category": "injection"}).status_code == 422
    renamed = owner.patch(
        "/api/photos/discover/people/" + person["id"], json={"title": "Lena", "revision": person["revision"]}
    )
    assert renamed.status_code == 200, renamed.text
    assert (
        owner.patch(
            "/api/photos/discover/people/" + person["id"],
            json={"title": "Wrong", "revision": person["revision"]},
        ).status_code
        == 409
    )
    annotations = owner.get("/api/photos/discover/photo/" + a["id"]).json()
    assert annotations["faces"][0]["name"] == "Lena"
    face = annotations["faces"][0]
    separated = owner.patch(
        "/api/photos/discover/faces/" + face["id"],
        json={"previous_person": face["person_id"], "revision": face["revision"]},
    )
    assert separated.status_code == 200, separated.text
    assert len(owner.get("/api/photos/discover/people", params=params).json()["items"]) == 2
    revision = annotations["analysis"]["revision"]
    assert (
        owner.put(
            "/api/photos/discover/photo/" + a["id"] + "/categories",
            json={"categories": ["food"], "revision": revision},
        ).status_code
        == 200
    )
    assert (
        owner.put(
            "/api/photos/discover/photo/" + a["id"] + "/categories",
            json={"categories": ["food"], "revision": revision},
        ).status_code
        == 409
    )
    assert (
        owner.put(
            "/api/photos/discover/photo/" + a["id"] + "/categories",
            json={"categories": ["invalid"], "revision": revision + 1},
        ).status_code
        == 422
    )
    # An already analyzed file is never overwritten by a repeated publication.
    from photo_fixtures import running_photo
    from server import photo_jobs
    photo_jobs.finish(running_photo(owner, a, "photo_analyze"), analysis=result())
    assert owner.get("/api/photos/discover/photo/" + a["id"]).json()["analysis"]["categories"] == [
        {"category": "food", "manual": True}
    ]
    owner.patch(
        "/api/files/" + a["id"],
        json={"name": a["name"], "folder_id": None, "revision": a["revision"], "trashed": True},
    ).raise_for_status()
    view = owner.get("/api/photos/discover", params=params).json()
    assert view["total"] == 1 and view["analyzed"] == 1
    assert next(c for c in view["categories"] if c["key"] == "food")["count"] == 0
    assert len(owner.get("/api/photos/discover/people", params=params).json()["items"]) == 1
    assert owner.get("/api/photos/discover/photo/" + a["id"]).status_code == 404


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


def test_validation_and_pictus_category_precision():
    from server.photo_categories import select_categories

    assert photo_analysis.validate(result()) == result()
    bad = result()
    bad["faces"][0]["embedding"][0] = float("nan")
    with pytest.raises(RuntimeError):
        photo_analysis.validate(bad)
    bad = result()
    bad["faces"][0]["box"] = [0.9, 0, 0.2, 0.2]
    with pytest.raises(RuntimeError):
        photo_analysis.validate(bad)
    assert select_categories([0.19, 0, 0.3, 0, 0, 0, 0, 0, 0, 0]) == [{"category": "food", "confidence": 0.3}]


def test_real_models_through_fenced_queue(monkeypatch, tmp_path):
    import os
    from pathlib import Path

    if not os.getenv("LUMEN_PHOTO_AI_PYTHON"):
        pytest.skip("Explicit local model environment required")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source = Path(os.getenv("LUMEN_PHOTO_TEST_IMAGE", ""))
    if not source.is_file():
        pytest.skip("Local synthetic qualification photo unavailable")
    a = upload(owner, private_owner(user), "Synthetic friends.png", source.read_bytes())
    run(owner, a)
    detail = owner.get("/api/photos/" + a["id"]).json()
    assert detail["ready"]
    annotations = owner.get("/api/photos/discover/photo/" + a["id"]).json()
    assert len(annotations["faces"]) == 3
    assert all(len(f["box"]) == 4 for f in annotations["faces"])
    assert annotations["analysis"]["categories"]
    assert owner.get("/api/files/" + a["id"] + "/content").content == source.read_bytes()
    # An identical second image groups the three people without joining co-occurring faces.
    b = upload(owner, private_owner(user), "Same friends.png", source.read_bytes())
    run(owner, b)
    people = owner.get("/api/photos/discover/people", params={}).json()[
        "items"
    ]
    assert len(people) == 3 and all(p["count"] == 2 for p in people)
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
    import os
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
    while os.path.exists(f"/proc/{child}") and Path(f"/proc/{child}/stat").read_text().split()[2] != "Z":
        assert time.monotonic() < deadline, "The analysis runtime survived its cancelled task"
        time.sleep(0.05)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert owner.get("/api/photos/discover/photo/" + photo["id"]).json()["analysis"] is None
    assert not list((tmp_path / "photo-jobs").glob("*"))
