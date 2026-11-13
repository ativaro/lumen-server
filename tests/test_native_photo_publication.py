from photo_fixtures import analysis_runtime
"""The actual native publisher rejects stale ownership and invalid inference before commit."""

from pathlib import Path
from uuid import uuid4
import pytest
from photo_fixtures import private_owner, running_photo
from test_auth import account
from test_photos import upload
from server import photo_jobs
from server.db import connection


@pytest.mark.parametrize("state", ["generation", "lease"])
def test_native_publisher_rejects_stale_generation_and_expired_lease(monkeypatch, tmp_path, state):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    task = running_photo(client, source)
    data = photo_jobs.process(task, lambda: None, lambda _: None)
    if state == "generation":
        task["generation"] += 1
    else:
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
    with pytest.raises(RuntimeError):
        photo_jobs.finish(task, data)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (source["id"],)).fetchone()
        assert not db.execute(
            "SELECT 1 FROM files WHERE saved_from=%s AND purpose='photo_preview'", (source["id"],)
        ).fetchone()
    assert not list((tmp_path / "photo-jobs").glob("*"))


@pytest.mark.parametrize(
    "analysis",
    [
        {"faces": [{"box": [0, 0, 1, 1], "embedding": [0] * 127}], "categories": []},
        {"faces": [{"box": [0.9, 0, 0.2, 1], "embedding": [0] * 128}], "categories": []},
        {"faces": [], "categories": [{"category": "unknown", "confidence": 0.5}]},
        {"faces": [], "categories": [{"category": "pet", "confidence": True}]},
    ],
)
def test_native_publisher_rejects_invalid_model_results(monkeypatch, tmp_path, analysis):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    analysis_runtime(monkeypatch, tmp_path)
    client, user = account()
    source = upload(client, private_owner(user))
    task = running_photo(client, source, "photo_analyze")
    with pytest.raises(RuntimeError):
        photo_jobs.finish(task, analysis=analysis)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s", (source["id"],)).fetchone()
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_native_publisher_rechecks_mobile_permission_epoch(monkeypatch, tmp_path):
    from test_mobile_scopes import paired_mobile
    from test_photo_mobile import grants

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    grants(owner, device, ["photos", "tasks"])
    source = upload(owner, private_owner(user))
    response = mobile.post("/api/photos/" + source["id"] + "/process", json={"request_id": str(uuid4())})
    response.raise_for_status()
    with connection() as db:
        epoch = db.execute("SELECT permissions_revision FROM devices WHERE id=%s", (device,)).fetchone()[
            "permissions_revision"
        ]
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
            (response.json()["id"],),
        ).fetchone()
    task["_mobile_permissions_revision"] = epoch
    data = photo_jobs.process(task, lambda: None, lambda _: None)
    grants(owner, device, ["tasks"])
    with pytest.raises(RuntimeError):
        photo_jobs.finish(task, data)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (source["id"],)).fetchone()


def test_native_publication_dies_with_its_worker_before_commit(monkeypatch, tmp_path, isolated_database):
    import json
    import os
    import signal
    import subprocess
    import sys
    import time
    from io import BytesIO
    from PIL import Image
    from server.rust_tools import database_url
    from server.desktop_app_session import origin

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    task = running_photo(client, source)
    directory = tmp_path / "photo-jobs" / (str(task["id"]) + "-parent-probe")
    directory.mkdir(parents=True)
    pixels = BytesIO()
    Image.new("RGB", (16, 12), "navy").save(pixels, format="WEBP")
    for name in ("thumbnail.webp", "preview.webp"):
        (directory / name).write_bytes(pixels.getvalue())
    script = """import json,os,subprocess,sys
body=json.load(sys.stdin);body['parent']=os.getpid()
child=subprocess.Popen([os.environ['LUMEN_RUST_TOOL_BINARY'],'photo-publish'],stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
print(child.pid,flush=True)
child.stdin.write(json.dumps(body).encode());child.stdin.close();child.wait()
"""
    environment = {
        **os.environ,
        "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"]),
        "LUMEN_ORIGIN": origin(),
    }
    with connection() as blocker:
        blocker.execute("SELECT 1 FROM tasks WHERE id=%s FOR UPDATE", (task["id"],))
        parent = subprocess.Popen(
            [sys.executable, "-c", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            text=True,
        )
        try:
            parent.stdin.write(
                json.dumps(
                    dict(
                        task=str(task["id"]),
                        generation=task["generation"],
                        directory=str(directory),
                        metadata={"width": 16, "height": 12},
                    )
                )
            )
            parent.stdin.close()
            child = int(parent.stdout.readline())
            deadline = time.monotonic() + 2
            while True:
                with connection() as observer:
                    waiting = observer.execute(
                        "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock' AND query LIKE '%%FROM tasks t%%FOR UPDATE%%') AS value"
                    ).fetchone()["value"]
                if waiting:
                    break
                assert parent.poll() is None and time.monotonic() < deadline
                time.sleep(0.01)
            parent.kill()
            assert parent.wait(timeout=3) == -signal.SIGKILL
            deadline = time.monotonic() + 3
            while True:
                try:
                    state = Path("/proc/" + str(child) + "/stat").read_text().rsplit(") ", 1)[1].split()
                except FileNotFoundError:
                    break
                # A container PID 1 may leave a dead orphan unreaped; kernel exit status proves SIGKILL.
                if state[0] == "Z":
                    assert int(state[49]) & 0x7F == signal.SIGKILL
                    break
                assert time.monotonic() < deadline, "Native publisher outlived its killed worker"
                time.sleep(0.01)
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=3)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (source["id"],)).fetchone()
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        )


def test_native_publication_preserves_large_valid_source_dimensions(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    task = running_photo(client, source)
    data = photo_jobs.process(task, lambda: None, lambda _: None)
    # Publication retains original dimensions; image decoder budgets are qualified separately.
    data["metadata"].update(width=100000, height=100)
    photo_jobs.finish(task, data)
    with connection() as db:
        row = db.execute("SELECT width,height FROM photos WHERE file_id=%s", (source["id"],)).fetchone()
        assert row == {"width": 100000, "height": 100}


def test_native_publication_reports_fixed_phase_timings_without_contents(monkeypatch, tmp_path, capsys):
    import json

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user), "Private title must stay private.png")
    task = running_photo(client, source)
    processed = photo_jobs.process(task, lambda: None, lambda _: None)
    photo_jobs.finish(task, processed)
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith('{"event"')]
    assert len(events) == 1
    event = events[0]
    assert event["task_id"] == str(task["id"]) and event["success"] and event["elapsed_ms"] > 0
    assert {row[0] for row in event["phases_ms"]} >= {
        "publish.authorize",
        "storage.write",
        "storage.verify",
        "database.close",
    }
    assert source["name"] not in json.dumps(event)
    assert set(event) == {"event", "entry_point", "task_id", "elapsed_ms", "success", "phases_ms"}


def test_native_photo_diagnostics_never_forward_unexpected_fields(capsys):
    import json
    from server.rust_tools import _photo_diagnostics

    task = str(uuid4())
    data = dict(
        event="photo.publication",
        task_id=task,
        elapsed_ms=10,
        success=True,
        phases_ms=[["storage.write", 5], ["PRIVATE_TOKEN", 5]],
        api_key="PRIVATE_KEY",
    )
    _photo_diagnostics(json.dumps(data), task)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and "PRIVATE" not in lines[0]
    for changed in (
        {"task_id": str(uuid4())},
        {"elapsed_ms": float("nan")},
        {"phases_ms": [["storage.write", 1]] * 65},
    ):
        _photo_diagnostics(json.dumps({**data, **changed}), task)
    assert not capsys.readouterr().err


def test_replaced_preview_keeps_file_identity_and_retires_only_current_markers(monkeypatch, tmp_path):
    from io import BytesIO
    from PIL import Image

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    first = running_photo(client, source)
    processed = photo_jobs.process(first, lambda: None, lambda _: None)
    photo_jobs.finish(first, processed)
    with connection() as db:
        before = db.execute("SELECT id,storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE saved_from=%s AND purpose='photo_preview' ORDER BY id", (source["id"],)).fetchall()
    assert len(before) == 2
    second = running_photo(client, source)
    changed = BytesIO()
    Image.new("RGB", (processed["metadata"]["width"], processed["metadata"]["height"]), "crimson").save(changed, format="WEBP")
    processed["images"] = {kind: changed.getvalue() for kind in ("thumbnail", "preview")}
    photo_jobs.finish(second, processed)
    with connection() as db:
        after = db.execute("SELECT id,storage_target,coalesce(storage_key,id::text) AS key FROM files WHERE saved_from=%s AND purpose='photo_preview' ORDER BY id", (source["id"],)).fetchall()
        assert [r["id"] for r in before] == [r["id"] for r in after]
        assert {r["key"] for r in before}.isdisjoint({r["key"] for r in after})
        for row in after:
            assert row["key"] != str(row["id"])
            assert not db.execute("SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s", (row["storage_target"], row["key"])).fetchone()
        for row in before:
            assert db.execute("SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s", (row["storage_target"], row["key"])).fetchone()
        assert db.execute("SELECT sha256 FROM files WHERE id=%s", (source["id"],)).fetchone()["sha256"] == source["sha256"]
