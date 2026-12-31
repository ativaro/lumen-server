from test_photo_arrivals import arrival, receive, account, report, library, uuid4, connection

from io import BytesIO
import json
from zipfile import ZipFile, ZIP_DEFLATED, ZipInfo
import warnings

from native_worker import execute
from test_rust_server_updates import Updater, control as control
from test_photos import png
from test_photo_import import start


class Pipe(BytesIO):
    """Written in one go: the checksum and sizes stand behind the data and in the directory only."""

    def seek(self, *_):
        raise OSError("not seekable")


def archive(*entries, stream=None):
    stream = stream or BytesIO()
    with warnings.catch_warnings(), ZipFile(stream, "w", compression=ZIP_DEFLATED) as out:
        warnings.simplefilter("ignore", UserWarning)
        for name, data in entries:
            with out.open(name, "w", force_zip64=True) as f:
                f.write(data if isinstance(data, bytes) else json.dumps(data).encode())
    return stream.getvalue()


def run_import(client, job, **params):
    response = client.post(
        "/api/photos/imports/" + job["id"] + "/start", json={"request_id": str(uuid4()), **params}
    )
    assert response.status_code == 200, response.text
    execute(response.json()["id"])
    result = report(client, job)
    assert result["task"]["state"] == "completed", result["task"]
    return result


def test_inventory_by_content_preserves_every_position_and_hides_pending_originals():
    client, user = account()
    job = arrival(client, library(client, user))
    link = ZipInfo("link.jpg")
    link.external_attr = 0o120777 << 16
    data = archive(
        ("A/1.png", png()),
        ("A/1.png", png(4, 8)),
        ("A/x", {"photoTakenTime": {"timestamp": "10"}}),
        ("../escape.png", png()),
        ("/absolute.png", png()),
        ("drive\\a.png", png()),
        (link, b"foo"),
        ("unknown.bin", b"abc"),
        ("more", archive(("B.png", png()))),
        ("broken.png", b"bad"),
    )
    receive(client, job, "one.data", data)
    result = run_import(client, job)
    assert len(result["items"]) == 10, result
    assert [i["path"] for i in result["items"]].count("A/1.png") == 2
    assert [i["state"] for i in result["items"]] == ["pending"] * 3 + ["skipped"] * 6 + ["failed"]
    assert all(i["error"] for i in result["items"][3:])
    assert result["missing"] == 1
    with connection() as db:
        assert not db.execute(
            """SELECT 1 FROM files WHERE author_id=%s AND
                              (purpose!='task_result' OR mime!='text/markdown')""",
            (user["id"],),
        ).fetchall()
        assert not client.get("/api/photos").json()["items"]
        assert (
            db.execute(
                "SELECT count(*) AS n FROM photo_import_items WHERE import_id=%s AND staged IS NOT NULL",
                (job["id"],),
            ).fetchone()["n"]
            == 2
        )
    assert len(run_import(client, job)["items"]) == 10


def test_corruption_keeps_the_other_entries_and_a_reason():
    client, user = account()
    job = arrival(client, library(client, user), 3)
    data = bytearray(archive(("one.png", png()), ("two.png", png(5, 5))))
    with ZipFile(BytesIO(data)) as z:
        data[z.getinfo("two.png").header_offset - 4] ^= 42
    receive(client, job, "one.zip", bytes(data))
    receive(client, job, "two.zip", b"PK\x03\x04truncated")
    result = run_import(client, job)
    assert [i["state"] for i in result["items"]] == ["failed", "pending"]
    assert result["unreadable"] == 1


def test_abandon_private_original_uses_the_existing_collector(isolated_database):
    from native_worker import collect_deleted

    client, user = account()
    job = arrival(client, library(client, user))
    receive(client, job, "one.zip", archive(("a.png", png())))
    run_import(client, job)
    with connection() as db:
        key = db.execute("SELECT staged FROM photo_import_items WHERE import_id=%s", (job["id"],)).fetchone()[
            "staged"
        ]
    collect_deleted()
    with connection() as db:
        assert db.execute("SELECT 1 FROM storage_objects WHERE key=%s", (str(key),)).fetchone()
    response = client.delete("/api/photos/imports/" + job["id"])
    assert response.status_code == 200, response.text
    collect_deleted()
    with connection() as db:
        assert not db.execute("SELECT 1 FROM storage_objects WHERE key=%s", (str(key),)).fetchone()


def test_no_read_after_write_access_is_withdrawn():
    from photo_fixtures import shared_library, set_role

    owner, user = account()
    actor, editor = account()
    from test_photos import configure

    project = shared_library(owner, editor, role="editor")
    root = configure(owner, project)
    job = arrival(actor, root)
    receive(actor, job, "a.zip", archive(("a.png", png())))
    set_role(owner, project, editor, "reader")
    reply = actor.post("/api/photos/imports/" + job["id"] + "/start", json={"request_id": str(uuid4())})
    assert reply.status_code in (403, 404)
    assert owner.get("/api/photos/imports/" + job["id"]).status_code == 404


def test_import_uses_photo_slots_and_maintenance_pause(control, isolated_database):
    import native_worker

    client, user = account()
    job = arrival(client, library(client, user))
    receive(client, job, "first", archive(("a.png", png())))
    task = start(client, job)
    with connection() as db:
        native_worker.apply_schema(db)
    native_worker.dispatch()
    with connection() as db:
        assert (
            db.execute(
                "SELECT queue_name FROM procrastinate_jobs WHERE args->>'task_id'=%s", (task["id"],)
            ).fetchone()["queue_name"]
            == "photo-previews"
        )
    status = {"available": True, "busy": False, "plan": {"id": "booked", "start": 0}}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        assert native_worker.step("drain:photo-previews")["processed"] == 0
        assert report(client, job)["task"]["state"] == "queued"
        status["plan"] = None
        assert native_worker.step("drain:photo-previews")["processed"] == 1
        assert report(client, job)["task"]["state"] == "completed"
    finally:
        updater.close()


def test_wrong_lengths_and_alias_headers_are_never_accepted():
    import struct

    client, user = account()
    job = arrival(client, library(client, user), 3)
    data = bytearray(archive(("a.png", png()), ("a.png", png())))
    first = data.index(b"PK\x01\x02")
    second = data.index(b"PK\x01\x02", first + 4)
    struct.pack_into("<I", data, second + 42, 0)
    receive(client, job, "overlap", bytes(data))
    forged = bytearray(archive(("wrong.png", png())))
    struct.pack_into("<I", forged, forged.index(b"PK\x01\x02") + 24, 1)
    receive(client, job, "short", bytes(forged))
    result = run_import(client, job)
    assert result["unreadable"] or any(i["state"] == "failed" for i in result["items"])
    assert not any(i["state"] == "pending" for i in result["items"])


def test_the_content_decides_the_type_and_macos_leftovers_are_named():
    from PIL import Image

    jpeg = BytesIO()
    Image.new("RGB", (18, 14), "green").save(jpeg, "JPEG")
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(
            ("a.HEIC", jpeg.getvalue()),
            ("b.jpg", png(7, 11)),
            ("__MACOSX/._a.HEIC", b"\x00\x05\x16\x07\x00\x02\x00\x00" + bytes(100)),
            ("c.jpg", b"neither picture nor note"),
        ),
    )
    result = run_import(client, job)
    assert [(i["state"], i["mime"]) for i in result["items"]] == [
        ("imported", "image/jpeg"),
        ("imported", "image/png"),
        ("skipped", ""),
        ("failed", "image/jpeg"),
    ], result
    assert result["items"][2]["error"] == "Begleitdatei von macOS, kein Bild."
    assert result["items"][3]["error"] == "Dateiinhalt passt nicht zum Bildformat."
    assert result["previews_pending"] == 0


def test_large_notes_are_read_without_holding_what_nobody_reads():
    import os
    import subprocess
    import sys
    from pathlib import Path
    import native_worker

    client, user = account()
    job = arrival(client, library(client, user), 1)
    many = b"[" + b'{"a":0},' * 1_000_000 + b"0]"
    notes = [
        ("big.json", b'{"photoTakenTime":{"timestamp":"10"},"more":' + many + b"}"),
        ("people.json", b'{"title":"a","geoData":' + many + b',"people":' + many + b"}"),
        ("list.json", many),
    ]
    receive(client, job, "notes.zip", archive(*notes))
    task = start(client, job)
    env = dict(os.environ, LUMEN_RUST_TOOL_BINARY=str(native_worker.binary()))
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parent), env.get("PYTHONPATH", "")])
    code = (
        "import sys, resource, native_worker; native_worker.execute(sys.argv[1]); "
        "print(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)"
    )
    done = subprocess.run([sys.executable, "-c", code, task["id"]], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
    peak = int(done.stdout.split()[-1]) // 1024
    print("PHOTO_NOTE_PEAK_MB", peak)
    result = report(client, job)
    assert [i["state"] for i in result["items"]] == ["pending", "pending", "skipped"], result
    assert peak < 300, peak


def test_import_gives_way_to_photo_work_that_waits(isolated_database):
    import native_worker

    first, person = account()
    second, other = account()
    long = arrival(first, library(first, person), 1)
    receive(first, long, "many.zip", archive(*((f"{i}.png", png(16, 8 + i)) for i in range(12))))
    short = arrival(second, library(second, other), 1)
    receive(second, short, "one.zip", archive(("a.png", png(9, 21))))
    ahead, behind = start(first, long), start(second, short)
    with connection() as db:
        native_worker.apply_schema(db)

    def states():
        with connection() as db:
            return [
                db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
                for task in (ahead, behind)
            ]

    native_worker.dispatch()
    native_worker.step("drain:photo-previews")
    assert states() == ["queued", "completed"], states()
    for _ in range(60):
        native_worker.dispatch()
        native_worker.step("drain:photo-previews")
        if states()[0] == "completed":
            break
    result = report(first, long)
    assert result["counts"]["imported"] == 12 and result["previews_pending"] == 0, result
