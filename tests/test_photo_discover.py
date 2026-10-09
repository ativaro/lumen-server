from uuid import uuid4
from copy import deepcopy
import pytest
from test_auth import account
from test_photos import upload
from server.db import connection
from server.worker import execute
from server import photo_analysis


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
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: deepcopy(result()))


def test_discover_filters_corrections_retry_and_cross_workspace(setup, monkeypatch):
    owner, user = account()
    stranger, other = account()
    a = upload(owner, user["workspace_id"])
    b = upload(owner, user["workspace_id"], "Second.png")
    hidden = upload(stranger, other["workspace_id"])
    run(owner, a)
    run(owner, b)
    run(stranger, hidden)
    params = {"workspace": str(user["workspace_id"])}
    view = owner.get("/api/photos/discover", params=params).json()
    assert view["analyzed"] == 2 and view["pending"] == []
    assert next(c for c in view["categories"] if c["key"] == "landscape")["count"] == 2
    persons = owner.get("/api/photos/discover/people", params=params).json()["items"]
    assert len(persons) == 1 and persons[0]["count"] == 2
    person = persons[0]
    assert stranger.get("/api/photos/discover", params=params).status_code == 403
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
    run(owner, a)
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


def test_merge_is_revision_bound_scoped_and_reader_cannot_analyze(setup, monkeypatch):
    owner, user = account()
    reader, person = account()
    workspace = owner.post("/api/workspaces", json={"title": "Discover tests"}).json()["id"]
    owner.post(
        "/api/workspaces/" + workspace + "/members", json={"email": person["email"], "role": "reader"}
    ).raise_for_status()
    a = upload(owner, workspace)
    b = upload(owner, workspace, "B.png")
    run(owner, a)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: result(1))
    run(owner, b)
    people = owner.get("/api/photos/discover/people", params={"workspace": workspace}).json()["items"]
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
    people = owner.get("/api/photos/discover/people", params={"workspace": workspace}).json()["items"]
    assert len(people) == 1 and people[0]["count"] == 2
    owner.delete("/api/workspaces/" + workspace + "/members/" + str(person["id"])).raise_for_status()
    assert reader.get("/api/photos/discover/people", params={"workspace": workspace}).status_code == 403


def test_cancelled_generation_and_changed_original_cannot_publish(setup, monkeypatch):
    owner, user = account()
    a = upload(owner, user["workspace_id"])

    def cancelled(task, *_):
        owner.post("/api/tasks/" + str(task["id"]) + "/cancel").raise_for_status()
        return result()

    monkeypatch.setattr(photo_analysis, "process", cancelled)
    task = owner.post("/api/photos/discover/analyze/" + a["id"], json={"request_id": str(uuid4())}).json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert owner.get("/api/photos/discover/photo/" + a["id"]).json()["analysis"] is None

    def replaced(*_):
        owner.patch(
            "/api/files/" + a["id"],
            json={"name": a["name"], "folder_id": None, "revision": a["revision"], "trashed": True},
        ).raise_for_status()
        return result()

    monkeypatch.setattr(photo_analysis, "process", replaced)
    task = owner.post("/api/photos/discover/analyze/" + a["id"], json={"request_id": str(uuid4())}).json()
    execute(task["id"])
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
    a = upload(owner, user["workspace_id"], "Synthetic friends.png", source.read_bytes())
    run(owner, a)
    detail = owner.get("/api/photos/" + a["id"]).json()
    assert detail["ready"]
    annotations = owner.get("/api/photos/discover/photo/" + a["id"]).json()
    assert len(annotations["faces"]) == 3
    assert all(len(f["box"]) == 4 for f in annotations["faces"])
    assert annotations["analysis"]["categories"]
    assert owner.get("/api/files/" + a["id"] + "/content").content == source.read_bytes()
    # An identical second image groups the three people without joining co-occurring faces.
    b = upload(owner, user["workspace_id"], "Same friends.png", source.read_bytes())
    run(owner, b)
    people = owner.get("/api/photos/discover/people", params={"workspace": str(user["workspace_id"])}).json()[
        "items"
    ]
    assert len(people) == 3 and all(p["count"] == 2 for p in people)
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_analysis_cancellation_terminates_child_and_removes_plaintext(monkeypatch, tmp_path):
    import concurrent.futures
    import subprocess
    import time
    from test_photos import start

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    owner, user = account()
    photo = upload(owner, user["workspace_id"])
    preview = start(owner, photo).json()
    execute(preview["id"])
    real = subprocess.Popen
    children = []

    def slow(*args, **kwargs):
        child = real(["/usr/bin/sleep", "60"], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(photo_analysis.subprocess, "Popen", slow)
    task = owner.post("/api/photos/discover/analyze/" + photo["id"], json={"request_id": str(uuid4())}).json()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(execute, task["id"])
        until = time.monotonic() + 10
        while not children and time.monotonic() < until:
            time.sleep(0.02)
        assert children
        owner.post("/api/tasks/" + task["id"] + "/cancel").raise_for_status()
        future.result(timeout=10)
    assert children[0].poll() is not None
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    assert owner.get("/api/photos/discover/photo/" + photo["id"]).json()["analysis"] is None
    assert not list((tmp_path / "photo-jobs").glob("*"))
