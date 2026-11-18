from photo_fixtures import analysis_runtime
"""The actual native publisher rejects stale ownership and invalid inference before commit."""

from pathlib import Path
from uuid import uuid4
import pytest
from photo_fixtures import private_owner, running_photo
from test_auth import account
from test_photos import upload
from database import connection








def test_native_publication_dies_with_its_worker_before_commit(monkeypatch, tmp_path, isolated_database):
    import json
    import os
    import signal
    import subprocess
    import sys
    import time
    from io import BytesIO
    from PIL import Image
    from native_tool import database_url
    from database import origin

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
            deadline = time.monotonic() + 60  # guards a hang only; the loop ends on the lock wait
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
            assert parent.wait(timeout=30) == -signal.SIGKILL
            deadline = time.monotonic() + 30  # guards a hang only; the loop ends when the child is gone
            while True:
                try:
                    state = Path("/proc/" + str(child) + "/stat").read_text().rsplit(") ", 1)[1].split()
                except (FileNotFoundError, ProcessLookupError):  # gone between open and read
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






def test_native_photo_diagnostics_never_forward_unexpected_fields(capsys):
    import json
    from native_tool import _photo_diagnostics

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


