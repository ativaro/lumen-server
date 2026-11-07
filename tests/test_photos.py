from photo_fixtures import private_owner
from photo_fixtures import system_data as system_data
from photo_fixtures import shared_library
import struct
import zlib
from uuid import uuid4
import pytest

from test_auth import account


def png(width=16, height=12):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    pixels = b"".join(b"\0" + bytes([45, 115, 170]) * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def configure(client, owner):
    from server.db import connection
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    with connection() as db:
        current = db.execute("SELECT * FROM photo_libraries WHERE data_owner=%s", (owner,)).fetchone()
        if current and current['enabled']:
            return str(current['folder_id'])
        # Synthetic project materials are seeded directly; no global target selector.
        folder = uuid4()
        db.execute("INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Photos')", (folder,owner))
    response = client.put('/api/photos/settings', json={'library_id':str(current['id']) if current else None,
        'enabled':True,'folder_id':str(folder),'revision':current['revision'] if current else 0})
    assert response.status_code == 200, response.text
    return response.json()['folder_id']



def upload(client, owner, name="Lake.png", data=None, **fields):
    folder = configure(client, owner)
    response = client.post(
        "/api/files",
        data={"folder": folder, **fields},
        files={"file": (name, png() if data is None else data, "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def start(client, file):
    return client.post("/api/photos/" + file["id"] + "/process", json={"request_id": str(uuid4())})


def test_photo_catalog_is_current_scoped_and_cursor_paginated(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, other = account()
    photos = [upload(owner, private_owner(user), f"Lake {n}.png") for n in range(3)]
    hidden = upload(stranger, private_owner(other), "Private.png")
    page = owner.get("/api/photos", params={ "limit": 2})
    assert page.status_code == 200, page.text
    body = page.json()
    assert len(body["items"]) == 2 and body["next_cursor"]
    second = owner.get(
        "/api/photos",
        params={ "limit": 2, "after": body["next_cursor"]},
    ).json()
    assert {f["id"] for f in body["items"] + second["items"]} == {f["id"] for f in photos}
    assert second["next_cursor"] is None
    assert owner.get("/api/photos/" + hidden["id"]).status_code == 404
    assert {p["id"] for p in stranger.get("/api/photos").json()["items"]} == {hidden["id"]}
    assert (
        owner.get(
            "/api/photos", params={ "after": hidden["id"]}
        ).status_code
        == 404
    )
    assert (
        owner.get(
            "/api/photos", params={ "after": "invalid"}
        ).status_code
        == 422
    )
    assert owner.get("/api/photos/" + photos[0]["id"] + "/thumbnail").status_code == 404


def test_photo_jobs_process_real_bytes_preserve_original_and_reuse_task_controls(monkeypatch, tmp_path):
    from server.worker import execute

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    photo = upload(owner, private_owner(user))
    assert start(stranger, photo).status_code == 404
    task_response = start(owner, photo)
    assert task_response.status_code == 200, task_response.text
    task = task_response.json()
    assert task["kind"] == "photo_process" and task["media_file"] == photo["id"]
    execute(task["id"])
    done = owner.get("/api/tasks/" + task["id"]).json()
    assert done["state"] == "completed", done
    detail = owner.get("/api/photos/" + photo["id"]).json()
    assert detail["width"] == 16 and detail["height"] == 12 and detail["processed_at"]
    assert detail["metadata"]["format"] == "png"
    for kind in ("thumbnail", "preview"):
        response = owner.get("/api/photos/" + photo["id"] + "/" + kind)
        assert response.status_code == 200 and response.headers["content-type"] == "image/webp"
        assert response.content.startswith(b"RIFF") and "no-store" in response.headers["cache-control"]
        assert stranger.get("/api/photos/" + photo["id"] + "/" + kind).status_code == 404
    assert owner.get("/api/files/" + photo["id"] + "/content").content == png()
    assert len(owner.get("/api/files", params={}).json()) == 1
    newer = owner.post(
        "/api/tasks/" + task["id"] + "/rerun", json={"revision": done["revision"], "request_id": str(uuid4())}
    )
    assert newer.status_code == 200, newer.text
    execute(newer.json()["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    assert owner.get("/api/tasks/" + newer.json()["id"]).json()["state"] == "completed"
    from server.db import connection

    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM files WHERE saved_from=%s AND purpose='photo_preview'",
                (photo["id"],),
            ).fetchone()["n"]
            == 2
        )
    assert not list((tmp_path / "photo-jobs").glob("*"))


def test_photo_publication_is_fenced_and_rolls_back_objects(monkeypatch, tmp_path, isolated_database):
    from server.worker import execute
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    photo = upload(owner, private_owner(user))
    request = {"request_id": str(uuid4())}
    task = owner.post("/api/photos/" + photo["id"] + "/process", json=request).json()
    assert owner.post("/api/photos/" + photo["id"] + "/process", json=request).json()["id"] == task["id"]
    with connection() as db:
        db.execute("CREATE FUNCTION photo_preview_failure() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.purpose='photo_preview' AND NEW.name='preview.webp' THEN RAISE EXCEPTION 'Synthetic publication failure'; END IF; RETURN NEW; END $$")
        db.execute("CREATE TRIGGER photo_preview_failure BEFORE INSERT ON files FOR EACH ROW EXECUTE FUNCTION photo_preview_failure()")
    try:
        execute(task["id"])
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER photo_preview_failure ON files")
            db.execute("DROP FUNCTION photo_preview_failure()")
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos").fetchone()
        assert not db.execute("SELECT 1 FROM files WHERE purpose='photo_preview'").fetchone()
        assert db.execute("SELECT count(*) AS n FROM storage_gc").fetchone()["n"] == 2
    # Duplicate queue delivery and an obsolete generation cannot publish later.
    execute(task["id"])
    another = start(owner, photo).json()
    execute(another["id"], generation=999)
    assert not owner.get("/api/photos/" + photo["id"]).json()["ready"]
    execute(another["id"])
    execute(another["id"])
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM files WHERE purpose='photo_preview' AND data_owner=%s",
                (private_owner(user),),
            ).fetchone()["n"]
            == 2
        )


def test_photo_processing_reads_encrypted_external_storage_and_fails_closed(
    monkeypatch,tmp_path,isolated_database,system_data
):
    import json
    from server.worker import execute
    from server.db import connection

    # NAS lives on the real secondary test volume; primary state is a tiny owned /tmp tree.
    monkeypatch.setenv('LUMEN_DATA',str(system_data))
    owner, user = account()
    root=tmp_path/'nas';root.mkdir();(root/'.lumen-storage').write_text('synthetic-volume')
    assert root.stat().st_dev!=system_data.stat().st_dev
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS',json.dumps({'nas':{'path':str(root),'marker':'synthetic-volume'}}))
    with connection() as db:db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    selected=owner.post('/api/storage/targets',json={'name':'Photo NAS','kind':'filesystem','root':'nas'})
    assert selected.status_code==200,selected.text
    destination=selected.json()['id']
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=true WHERE id=%s", (destination,))
    for category in ("data", "photos", "app_data"):
        owner.put("/api/storage/classes/" + category, json={"target_id": destination}).raise_for_status()
    photo = upload(owner, private_owner(user))
    task = start(owner, photo).json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    assert owner.get("/api/files/" + photo["id"] + "/content").content == png()
    assert owner.get("/api/photos/" + photo["id"] + "/preview").content.startswith(b"RIFF")
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM storage_objects WHERE target_id=%s AND header IS NOT NULL",
                (destination,),
            ).fetchone()["n"]
            >= 3
        )
    (tmp_path / "nas/.lumen-storage").unlink()
    assert owner.get("/api/photos/" + photo["id"] + "/preview").status_code != 200
    task = start(owner, photo).json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert not list((system_data/'photo-jobs').glob('*'))
    (tmp_path / "nas/.lumen-storage").write_text("synthetic-volume")
    assert owner.get("/api/files/" + photo["id"] + "/content").content == png()
    assert owner.get("/api/photos/" + photo["id"] + "/preview").status_code == 200
    retry = start(owner, photo).json()
    execute(retry["id"])
    assert owner.get("/api/tasks/" + retry["id"]).json()["state"] == "completed"
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"


def test_running_photo_child_stops_on_cancel_and_timeout(monkeypatch, tmp_path):
    import concurrent.futures
    import time
    from server.worker import execute
    from server import photo_jobs

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    executable = tmp_path / "slow-decoder"
    executable.write_text("#!/bin/sh\nexec /usr/bin/sleep 60\n")
    executable.chmod(0o700)
    monkeypatch.setenv("LUMEN_PHOTO_BIN", str(executable))
    owner, user = account()
    photo = upload(owner, private_owner(user))
    real = photo_jobs.subprocess.Popen
    children = []

    def launch(*args, **kwargs):
        child = real(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(photo_jobs.subprocess, "Popen", launch)
    task = start(owner, photo).json()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(execute, task["id"])
        until = time.monotonic() + 10
        while not children and time.monotonic() < until:
            time.sleep(0.02)
        assert children, "Decoder was not started"
        owner.post("/api/tasks/" + task["id"] + "/cancel").raise_for_status()
        future.result(timeout=10)
    assert children[0].poll() is not None
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    # Advance only the decoder's elapsed-time clock, leaving queue leases real.
    from types import SimpleNamespace

    elapsed = iter([0, 10000])
    monkeypatch.setattr(
        photo_jobs, "time", SimpleNamespace(monotonic=lambda: next(elapsed), sleep=time.sleep)
    )
    task = start(owner, photo).json()
    execute(task["id"])
    failed = owner.get("/api/tasks/" + task["id"]).json()
    assert failed["state"] == "failed" and "Zeitlimit" in failed["error"]
    assert all(child.poll() is not None for child in children)
    assert not list((tmp_path / "data/photo-jobs").glob("*"))


def test_photos_reject_readers_and_revalidate_original_before_publication(monkeypatch, tmp_path):
    from server.worker import execute
    from server import photo_jobs

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    reader, person = account()
    data_owner = shared_library(owner, person)
    photo = upload(owner, data_owner)
    assert reader.get("/api/photos/" + photo["id"]).status_code == 200
    assert start(reader, photo).status_code == 403
    real = photo_jobs.process

    def replace_after_processing(task, check, progress):
        result = real(task, check, progress)
        upload(owner, data_owner, data=png(12, 16), replaces=photo["id"])
        return result

    monkeypatch.setattr(photo_jobs, "process", replace_after_processing)
    task = start(owner, photo).json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert owner.get("/api/photos/" + photo["id"] + "/thumbnail").status_code == 404
    from server.db import connection

    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (photo["id"],)).fetchone()


def test_cancelled_photo_job_cannot_publish_and_invalid_image_is_explicit(monkeypatch, tmp_path):
    from server.worker import execute
    from server import photo_jobs
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    photo = upload(owner, private_owner(user))
    real = photo_jobs.process

    def cancel_after_processing(task, check, progress):
        result = real(task, check, progress)
        owner.post("/api/tasks/" + str(task["id"]) + "/cancel").raise_for_status()
        return result

    monkeypatch.setattr(photo_jobs, "process", cancel_after_processing)
    task = start(owner, photo).json()
    execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photos WHERE file_id=%s", (photo["id"],)).fetchone()
    monkeypatch.setattr(photo_jobs, "process", real)
    broken = upload(owner, private_owner(user), "Broken.png", b"not an image")
    task = start(owner, broken).json()
    execute(task["id"])
    failed = owner.get("/api/tasks/" + task["id"]).json()
    assert failed["state"] == "failed" and "Bild" in failed["error"]
    assert not list((tmp_path / "photo-jobs").glob("*"))


@pytest.mark.parametrize("cancel_first", [False, True])
def test_photo_queue_recovers_after_worker_death(monkeypatch, tmp_path, isolated_database, cancel_first):
    import os
    from pathlib import Path
    import subprocess
    import sys
    import time
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user = account()
    photo = upload(owner, private_owner(user))
    slow = tmp_path / "slow-decoder"
    slow.write_text("#!/bin/sh\nexec /usr/bin/sleep 60\n")
    slow.chmod(0o700)
    environment = os.environ.copy()
    real_binary = environment["LUMEN_PHOTO_BIN"]
    environment["LUMEN_PHOTO_BIN"] = str(slow)

    def wait_for(condition):
        end = time.monotonic() + 25
        while time.monotonic() < end:
            value = condition()
            if value:
                return value
            time.sleep(0.1)
        raise AssertionError("Worker condition timed out; see worker.log in the test directory")

    with (tmp_path / "worker.log").open("w") as log:
        worker = subprocess.Popen(
            [sys.executable, "-m", "server.worker"], env=environment, stdout=log, stderr=log
        )
        try:
            task = start(owner, photo).json()

            def decoder_pid():
                # Verify death of the actual codec, not just of its Rust supervisor.
                def children(pid):
                    for path in Path(f"/proc/{pid}/task").glob("*/children"):
                        try:
                            for child in path.read_text().split():
                                yield int(child), Path(f"/proc/{child}/cmdline").read_bytes().split(b"\0")
                        except (FileNotFoundError, ProcessLookupError):
                            continue

                for supervisor, args in children(worker.pid):
                    if b"photo-codec" in args:
                        for child, command in children(supervisor):
                            if command[0] == b"/usr/bin/sleep":
                                return child
                return None

            child = wait_for(decoder_pid)
            if cancel_first:
                # Freeze the worker to hit the gap between API cancellation and its finally.
                import signal
                # New task authority checks hold their real advisory lock. Stop only
                # between those short transactions, otherwise cancel waits on a
                # deliberately suspended lock owner and the test cannot reach kill().
                def freeze_between_checks():
                    os.kill(worker.pid,signal.SIGSTOP)
                    stopped,status=os.waitpid(worker.pid,os.WUNTRACED)
                    assert stopped==worker.pid and os.WIFSTOPPED(status)
                    with connection() as db:
                        idle=db.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok',
                            ('desktop-task:'+str(task['id']),)).fetchone()['ok']
                    if idle:return True
                    os.kill(worker.pid,signal.SIGCONT)
                    return False
                wait_for(freeze_between_checks)
                owner.post("/api/tasks/" + task["id"] + "/cancel").raise_for_status()
            worker.kill()
            worker.wait(timeout=5)

            def child_gone():
                try:
                    return Path(f"/proc/{child}/stat").read_text().split()[2] == "Z"
                except (FileNotFoundError, ProcessLookupError):
                    return True

            wait_for(child_gone)
            # Simulate lease expiry in this disposable DB; do not wait a real minute.
            with connection() as db:
                db.execute(
                    "UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],)
                )
            environment["LUMEN_PHOTO_BIN"] = real_binary
            worker = subprocess.Popen(
                [sys.executable, "-m", "server.worker"], env=environment, stdout=log, stderr=log
            )
            expected = "cancelled" if cancel_first else "interrupted"
            wait_for(lambda: owner.get("/api/tasks/" + task["id"]).json()["state"] == expected)
            wait_for(lambda: not list((tmp_path / "data/photo-jobs").glob("*")))
            old = owner.get("/api/tasks/" + task["id"]).json()
            again = owner.post(
                "/api/tasks/" + task["id"] + "/rerun",
                json={"revision": old["revision"], "request_id": str(uuid4())},
            )
            assert again.status_code == 200, again.text
            wait_for(lambda: owner.get("/api/tasks/" + again.json()["id"]).json()["state"] == "completed")
            assert owner.get("/api/photos/" + photo["id"] + "/preview").content.startswith(b"RIFF")
            assert owner.get("/api/files/" + photo["id"] + "/content").content == png()
            assert not list((tmp_path / "data/photo-jobs").glob("*"))
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)


def test_changed_preview_bytes_publish_matching_hash_without_leaking_quota(monkeypatch, tmp_path):
    import hashlib
    from server import photo_jobs
    from server.worker import execute
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    source = upload(client, private_owner(user))
    execute(start(client, source).json()["id"])
    with connection() as db:
        before = db.execute(
            "SELECT f.* FROM photos p JOIN files f ON f.id=p.preview_id WHERE p.file_id=%s", (source["id"],)
        ).fetchone()
    real_process = photo_jobs.process

    def changed(task, check, progress):
        result = real_process(task, check, progress)
        result["images"] = {
            kind: content[:-2] + b"\xff\xfe\x00\x05new" + content[-2:]
            for kind, content in result["images"].items()
        }
        return result

    monkeypatch.setattr(photo_jobs, "process", changed)
    task = start(client, source).json()
    execute(task["id"])
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    with connection() as db:
        after = db.execute(
            "SELECT f.* FROM photos p JOIN files f ON f.id=p.preview_id WHERE p.file_id=%s", (source["id"],)
        ).fetchone()
        assert (
            db.execute(
                "SELECT count(*) AS n FROM files WHERE purpose='photo_preview' AND data_owner=%s",
                (private_owner(user),),
            ).fetchone()["n"]
            == 2
        )
        assert db.execute(
            "SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s",
            (before["storage_target"], before["storage_key"] or str(before["id"])),
        ).fetchone()
    content = client.get("/api/photos/" + source["id"] + "/preview").content
    assert after["id"] == before["id"] and after["storage_key"] != (
        before["storage_key"] or str(before["id"])
    )
    assert after["sha256"] == hashlib.sha256(content).hexdigest() and after["size"] == len(content)
    assert client.get("/api/files/" + source["id"] + "/content").content == png()


def test_ten_thousand_photos_have_no_catalog_cutoff(monkeypatch, tmp_path):
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    folder = configure(client, private_owner(user))
    with connection() as db:
        db.execute(
            """INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,folder_id)
               SELECT id,id,%s,%s,'Scale ' || n || '.png','image/png',1,repeat('a',64),%s
               FROM (SELECT gen_random_uuid() AS id,n FROM generate_series(1,10001) n) seed""",
            (private_owner(user), user["id"], folder),
        )
    seen, cursor = set(), None
    for _ in range(101):
        params = { "limit": 100}
        if cursor:
            params["after"] = cursor
        response = client.get("/api/photos", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        identities = {photo["id"] for photo in page["items"]}
        assert not identities & seen
        seen.update(identities)
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 10001 and cursor is None
