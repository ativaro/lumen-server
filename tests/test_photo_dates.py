"""One capture clock for originals, existing libraries, edits and the paged feed."""
import json
import os
import subprocess
import time
from io import BytesIO
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from PIL import Image
from psycopg import sql
from psycopg.conninfo import make_conninfo

from database import connection
from photo_fixtures import private_owner, raster
from test_auth import account
from test_photos import upload


@pytest.mark.parametrize("fmt,mime", [
    ("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp"),
    ("TIFF", "image/tiff"), ("TIFF", "image/x-adobe-dng"), ("TIFF", "image/x-nikon-nef"),
    ("TIFF", "image/x-sony-arw"), ("TIFF", "image/x-canon-cr2"), ("HEIC", "image/heic"),
])
def test_isolated_capture(tmp_path, fmt, mime):
    image = Image.new("RGB", (64, 48), "red")
    tags = Image.Exif()
    tags[271] = "Synthetic"
    tags[272] = "Example"
    tags[34665] = {36867: "2019:08:04 23:30:01", 36881: "+05:00"}
    src = tmp_path / "original"
    if fmt == "HEIC":
        image.save(tmp_path / "a.jpg", "JPEG", exif=tags)
        subprocess.run(["convert", tmp_path / "a.jpg", "heic:" + str(src)], check=True)
    else:
        image.save(src, fmt, exif=tags.tobytes())
    run = raster(tmp_path, mime, "metadata")
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["captured_local"] == "2019:08:04 23:30:01"
    assert (result["make"], result["model"]) == ("Synthetic", "Example")


@pytest.mark.parametrize("original", ["", "broken", "0000:00:00 00:00:00", "1904:01:01 00:00:00",
                                       "1970:01:01 00:00:00", "2099:12:31 11:12:13"])
def test_create_date_when_original_is_invalid(tmp_path, original):
    tags = Image.Exif()
    tags[34665] = {36867: original, 36868: "2019:08:14 10:32:00"}
    Image.new("RGB", (64, 48), "red").save(tmp_path / "original", "JPEG", exif=tags)
    run = raster(tmp_path, "image/jpeg", "metadata")
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["captured_local"] == "2019:08:14 10:32:00"


@pytest.mark.parametrize("text,expected", [
    ("2019-08-04 10:11:12", "2019:08:04 10:11:12"), ("2019:08:04T10:11:12", "2019:08:04 10:11:12"),
    ("2019:08:04 10:11", "2019:08:04 10:11:00"), ("2019:08:04 10:11:12.5", "2019:08:04 10:11:12"),
    ("2019:08:04", "2019:08:04 00:00:00"), ("2019:08:04 24:00:00", "2019:08:04 00:00:00"),
    ("2019:08:04   :  :  ", "2019:08:04 00:00:00"), ("2019:02:31 10:11:12", None), ("1970-01-01 00:00", None),
])
@pytest.mark.parametrize("tag", [36867, 36868])
def test_a_date_written_in_another_way_is_read_too(tmp_path, tag, text, expected):
    tags = Image.Exif()
    tags[34665] = {tag: text}
    Image.new("RGB", (64, 48), "red").save(tmp_path / "original", "JPEG", exif=tags)
    run = raster(tmp_path, "image/jpeg", "metadata")
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout).get("captured_local") == expected


@pytest.mark.parametrize("suffix,extra,key,expected", [
    ("mov", ["-movflags", "use_metadata_tags",
             "-metadata", "com.apple.quicktime.location.ISO6709=+47.5000+008.2500+0430.000/",
             "-metadata", "com.apple.quicktime.model=Example", "-metadata",
             "com.apple.quicktime.creationdate=2019-08-04T23:30:01-0500"], "captured_local", "2019:08:04 23:30:01"),
    ("mp4", [], "captured_utc", "2019-08-05T04:30:01Z"),
])
def test_movie_clocks(tmp_path, suffix, extra, key, expected):
    video = tmp_path / ("a." + suffix)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=64x48:duration=1",
                    "-metadata", "creation_time=2019-08-05T04:30:01Z", *extra, video], check=True)
    video.rename(tmp_path / "original")
    run = raster(tmp_path, "video/quicktime" if suffix == "mov" else "video/mp4", "metadata")
    assert run.returncode == 0, run.stderr
    tags = json.loads(run.stdout)
    assert tags[key] == expected
    if suffix == "mov":
        assert (tags["model"], tags["latitude"], tags["longitude"]) == ("Example", 47.5, 8.25)


def test_month_jump_in_both_directions_and_live_photo():
    client, user = account()
    owner = private_owner(user)
    files = [upload(client, owner, name) for name in ("A.jpeg", "B.png", "C.png", "a.MOV")]
    with connection() as db:
        for item, day, mime in zip(files, ["2020-01-10", "2019-08-02", "2018-01-01", "2020-01-10"],
                                   ["image/jpeg", "image/png", "image/png", "video/quicktime"]):
            db.execute("UPDATE files SET taken=%s,mime=%s WHERE id=%s", (day, mime, item["id"]))

    def page(**query):
        response = client.get("/api/photos", params={"limit": 1, **query})
        assert response.status_code == 200, response.text
        return response.json()

    stranger, outsider = account()
    upload(stranger, private_owner(outsider), "Other.png")
    result = page(month="2019-08", months="true")
    assert result["months"] == [{"month": m, "count": 1} for m in ["2020-01", "2019-08", "2018-01"]]
    assert result["items"][0]["id"] == files[1]["id"]
    assert page(after=result["next_cursor"])["items"][0]["id"] == files[2]["id"]
    first = page(before=result["previous_cursor"])["items"][0]
    assert first["id"] == files[0]["id"] and first["live_video_id"] == files[3]["id"]
    assert page(q="B.", months="true")["months"] == result["months"][1:2]
    assert client.get("/api/photos?month=2019-13").status_code == 422
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (files[0]["id"],))
    assert page()["items"][0]["id"] == files[3]["id"]
    assert page(trash="true")["items"][0]["id"] == files[0]["id"]


def test_refresh_and_variant_keep_camera_without_republishing(monkeypatch, tmp_path, isolated_database):
    from io import BytesIO
    from uuid import uuid4
    from test_photos import start
    from native_worker import execute, step
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    image = BytesIO()
    tags = Image.Exif()
    tags[272] = "Camera"
    tags[34665] = {36867: "2019:08:04 17:45:00"}
    tags[34853] = {1: "N", 2: (48, 30, 0), 3: "W", 4: (5, 0, 0)}
    Image.new("RGB", (64, 48), "red").save(image, "PNG", exif=tags)
    photo = upload(client, private_owner(user), "20250101.png", image.getvalue())
    execute(start(client, photo).json()["id"])
    path = "/api/photos/" + photo["id"]

    def facts():
        return client.get(path).json()["metadata"]

    def unchanged():
        with connection() as db:
            return db.execute("SELECT f.updated,f.revision,f.version,p.processed_at,p.preview_id,p.thumbnail_id,"
                              "(SELECT count(*) FROM tasks) AS tasks FROM files f JOIN photos p ON p.file_id=f.id "
                              "WHERE f.id=%s", (photo["id"],)).fetchone()

    original = facts()
    assert original["captured_local"] == "2019:08:04 17:45:00"
    assert original["latitude"] == 48.5 and original["longitude"] == -5
    before = unchanged()
    with connection() as db:
        db.execute("UPDATE files SET taken=NULL WHERE id=%s", (photo["id"],))
        db.execute("UPDATE photos SET processor_version=1,metadata=metadata-'captured_local'-'model' WHERE file_id=%s",
                   (photo["id"],))
    step("photos")
    assert facts() == original and unchanged() == before
    with connection() as db:
        assert db.execute("SELECT processor_version FROM photos WHERE file_id=%s", (photo["id"],)).fetchone()["processor_version"] == 2
    task = client.post(path + "/variants", json={"request_id": str(uuid4()), "recipe": {"rotation": 1}})
    assert task.status_code == 200, task.text
    execute(task.json()["id"])
    copy, = [row for row in client.get("/api/photos").json()["items"] if row["id"] != photo["id"]]
    for key in ("captured_local", "captured_source", "latitude", "longitude", "model"):
        assert copy["metadata"][key] == original[key]
    assert copy["taken"].startswith("2019-08-04")


def test_filename_date_and_invalid_names(monkeypatch, tmp_path):
    from native_worker import execute
    from test_photos import start
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    for name, date in [("IMG20240229-x", "2024:02:29"), ("明2019-08-01", "2019:08:01"),
                       ("a19910229", None), ("12320240229", None), ("201908010", None), ("20991231", None)]:
        item = upload(client, private_owner(user), name + ".png")
        execute(start(client, item).json()["id"])
        meta = client.get("/api/photos/" + item["id"]).json()["metadata"]
        assert meta.get("captured_local") == (date + " 00:00:00" if date else None)
        assert meta.get("captured_source") == ("name" if date else None)


def test_unreadable_movie_uses_name_without_playback_and_utc_uses_saved_zone(monkeypatch, tmp_path, isolated_database):
    from native_worker import step
    from test_photos import configure
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    client, user = account()
    folder = configure(client, private_owner(user))
    movie = tmp_path / "fixture.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=64x48:duration=1",
                    "-metadata", "creation_time=2019-08-05T04:30:01Z", movie], check=True)
    with connection() as db:
        db.execute("""INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,'{"timezone":"America/Los_Angeles"}')
                   ON CONFLICT(user_id) DO UPDATE SET delivery=excluded.delivery""", (user["id"],))
    for name, content, clock in [("clip.mp4", movie.read_bytes(), "2019:08:04 21:30:01"),
                                 ("20230430.mp4", b"damaged", "2023:04:30 00:00:00")]:
        video = client.post("/api/files", data={"folder": folder}, files={"file": (name, content, "video/mp4")}).json()
        step("photos")
        row = client.get("/api/photos/" + video["id"]).json()
        assert not row["ready"] and row["metadata"]["captured_local"] == clock
        assert "playback_id" not in row["metadata"]


def test_a_video_read_only_for_its_date_can_be_deleted_for_good(monkeypatch, tmp_path, isolated_database):
    from native_worker import step
    from test_photos import configure
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    client, user = account()
    folder = configure(client, private_owner(user))
    video = client.post("/api/files", data={"folder": folder},
                        files={"file": ("20230430.mp4", b"damaged", "video/mp4")}).json()
    step("photos")
    assert dated(video)["version"] == 2
    client.patch("/api/files/" + video["id"], json={"name": video["name"], "revision": video["revision"],
                                                    "folder_id": None, "trashed": True}).raise_for_status()
    confirmation = client.post("/api/drive/trash", json={"all": True}).json()["confirmation"]
    emptied = client.post("/api/drive/trash", json={"all": True, "confirmation": confirmation})
    assert emptied.status_code == 200, emptied.text
    assert dated(video) is None


def test_unavailable_storage_is_retried_without_writing_drive_history(monkeypatch, tmp_path, isolated_database):
    from native_worker import execute, step
    from test_photos import start
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "online"))
    client, user = account()
    item = upload(client, private_owner(user), "IMG_20221006.png")
    execute(start(client, item).json()["id"])
    with connection() as db:
        db.execute("UPDATE photos SET processor_version=1,metadata='{}' WHERE file_id=%s", (item["id"],))
        db.execute("UPDATE files SET taken=NULL WHERE id=%s", (item["id"],))

    def state():
        with connection() as db:
            return db.execute("SELECT p.processor_version, f.taken::date::text AS day, "
                              "(SELECT count(*) FROM events) AS events FROM photos p JOIN files f ON p.file_id=f.id "
                              "WHERE f.id=%s", (item["id"],)).fetchone()

    start_state = state()
    with monkeypatch.context() as missing:
        missing.setenv("LUMEN_DATA", str(tmp_path / "offline"))
        step("photos")
    assert state() == start_state
    step("photos")
    assert state() == {**start_state, "processor_version": 2, "day": "2022-10-06"}
    step("photos")
    assert state() == {**start_state, "processor_version": 2, "day": "2022-10-06"}


def test_the_copy_a_hard_end_left_goes_with_the_next_read(monkeypatch, tmp_path, isolated_database):
    from native_worker import step
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = processed(client, user, "IMG_20200101.png")
    as_migrated(photo, "", None)
    # Power went while a file was copied for its read: the folder and the copy in it stayed.
    left = tmp_path / "photo-jobs" / "capture"
    left.mkdir(mode=0o700)
    (left / "original").write_bytes(b"a whole video")
    step("photos")
    assert dated(photo)["taken"] == "2020-01-01 00:00:00"
    assert list((tmp_path / "photo-jobs").glob("capture*")) == []


MIGRATIONS = Path(__file__).parents[1] / "server/migrations"


@pytest.fixture
def before_505(monkeypatch):
    """A database as the delivered schema left it, before migration 505."""
    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_capture_migration_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        with connection() as db:
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name < "505":
                    db.execute(path.read_text())
        yield
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def test_the_update_keeps_every_date_the_person_sees(before_505):
    cases = {
        "2019:08:04 17:45:00": "2019-08-04 17:45:00",
        "2019-08-04T10:00:00": "2019-08-04 10:00:00",
        "2019-08-04 10:00": "2019-08-04 10:00:00",
        "2019:08:04": "2019-08-04 00:00:00",
        "2019:08:04 24:00:00": "2019-08-04 00:00:00",
        "2019:08:04   :  :  ": "2019-08-04 00:00:00",
        "0000:00:00 00:00:00": None,
        "2019:02:31 10:00:00": None,
        "": None,
    }
    ids = {}
    with connection() as db:
        db.execute("SET LOCAL session_replication_role=replica")
        for text in cases:
            ids[text] = uuid4()
            db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose) "
                       "VALUES(%s,ROW(%s,NULL)::lumen_data_owner,%s,'a.jpg','image/jpeg',1,%s,%s,'local','user')",
                       (ids[text], uuid4(), uuid4(), "0" * 64, ids[text]))
            db.execute("INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,metadata,processor_version) "
                       "SELECT id,data_owner,%s,%s,1,1,jsonb_build_object('captured_local',%s::text),1 FROM files WHERE id=%s",
                       (uuid4(), uuid4(), text, ids[text]))
    with connection() as db:
        db.execute(next(MIGRATIONS.glob("505_*.sql")).read_text())
        taken = {row["id"]: row["taken"] for row in db.execute("SELECT id,taken::text AS taken FROM files")}
    assert {text: taken[ids[text]] for text in cases} == cases


def processed(client, user, name, content=None):
    from native_worker import execute
    from test_photos import start
    photo = upload(client, private_owner(user), name, content)
    execute(start(client, photo).json()["id"])
    return photo


def as_migrated(photo, stored, taken):
    """A photo the old reader processed, as migration 505 leaves it."""
    from psycopg.types.json import Jsonb
    with connection() as db:
        db.execute("UPDATE photos SET processor_version=1,metadata=%s WHERE file_id=%s",
                   (Jsonb({"captured_local": stored}), photo["id"]))
        db.execute("UPDATE files SET taken=%s WHERE id=%s", (taken, photo["id"]))


def dated(photo):
    with connection() as db:
        return db.execute("SELECT f.taken::text AS taken,p.processor_version AS version,"
                          "p.metadata->>'captured_local' AS local,p.metadata->>'captured_source' AS source "
                          "FROM files f JOIN photos p ON p.file_id=f.id WHERE f.id=%s", (photo["id"],)).fetchone()


def test_an_upload_with_a_date_written_in_another_way_stands_on_its_day(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    tags = Image.Exif()
    tags[34665] = {36867: "2019-08-04T10:11"}
    content = BytesIO()
    Image.new("RGB", (64, 48), "red").save(content, "JPEG", exif=tags)
    photo = processed(client, user, "a.jpg", content.getvalue())
    assert dated(photo) == {"taken": "2019-08-04 10:11:00", "version": 2,
                            "local": "2019:08:04 10:11:00", "source": "file"}


def test_paused_jobs_do_not_hold_up_the_refresh(monkeypatch, tmp_path, isolated_database):
    from native_worker import running_task, step
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = processed(client, user, "IMG_20200101.png")
    # As many paused jobs as this machine has lanes: they must hold none of them.
    places = step("photos")["places"]
    as_migrated(photo, "", None)
    paused = account()[1]
    for _ in range(places):
        running_task(paused, state="paused", photo_background=True, kind="photo_process")
    step("photos")
    assert dated(photo)["version"] == 2
    other, person = account()
    new = upload(other, private_owner(person), "b.png")
    step("photos")
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE photo_background AND media_file=%s",
                          (new["id"],)).fetchone()["n"] == 1


def test_a_date_the_new_reader_cannot_find_stays(monkeypatch, tmp_path, isolated_database):
    from native_worker import step
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    kept = processed(client, user, "IMG_20200101.png")
    as_migrated(kept, "2019-08-04 10:00:00", "2019-08-04 10:00:00")
    step("photos")
    assert dated(kept) == {"taken": "2019-08-04 10:00:00", "version": 2,
                           "local": "2019:08:04 10:00:00", "source": "file"}
    empty = processed(client, user, "IMG_20210101.png")
    as_migrated(empty, "1970:01:01 00:00:00", "1970-01-01 00:00:00")
    step("photos")
    assert dated(empty) == {"taken": "2021-01-01 00:00:00", "version": 2,
                            "local": "2021:01:01 00:00:00", "source": "name"}


def test_a_camera_ahead_of_the_zone_keeps_its_date(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    clock = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y:%m:%d 00:00:01")
    tags = Image.Exif()
    tags[34665] = {36867: clock}
    content = BytesIO()
    Image.new("RGB", (64, 48), "red").save(content, "PNG", exif=tags)
    photo = processed(client, user, "a.png", content.getvalue())
    assert dated(photo)["local"] == clock


def test_a_damaged_object_is_not_read_without_end(monkeypatch, tmp_path, isolated_database):
    import native_worker
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    client, user = account()
    photo = processed(client, user, "a.png")
    as_migrated(photo, "", None)
    with connection() as db:
        db.execute("UPDATE files SET sha256=%s WHERE id=%s", ("0" * 64, photo["id"]))
    log = tmp_path / "worker.log"
    with log.open("w") as output:
        worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=output)
    try:
        def until(done):
            end = time.monotonic() + 40
            while not done():
                assert time.monotonic() < end, log.read_text()[-2000:]
                time.sleep(0.5)

        until(lambda: "photo metadata" in log.read_text())
        video = upload(client, private_owner(user), "20230430.mp4", b"damaged")
        with connection() as db:
            db.execute("UPDATE files SET mime='video/mp4' WHERE id=%s", (video["id"],))

        def video_dated():
            with connection() as db:
                return db.execute("SELECT taken IS NOT NULL AS done FROM files WHERE id=%s",
                                  (video["id"],)).fetchone()["done"]

        until(video_dated)
        time.sleep(8)
        assert log.read_text().count("photo metadata") == 1
    finally:
        worker.terminate()
        worker.wait(timeout=30)


def test_covers_are_pieces_with_a_preview(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = processed(client, user, "a.png")
    video = upload(client, private_owner(user), "b.mp4")
    today = datetime.now(timezone.utc).strftime("%m-%d")
    with connection() as db:
        db.execute("UPDATE files SET mime='video/mp4' WHERE id=%s", (video["id"],))
        db.execute("INSERT INTO photos(file_id,data_owner,processor_version) "
                   "SELECT id,data_owner,2 FROM files WHERE id=%s", (video["id"],))
        for item, clock in [(photo, "08:00"), (video, "09:00")]:
            db.execute("UPDATE files SET taken=%s WHERE id=%s", (f"2016-{today} {clock}", item["id"]))
            db.execute("UPDATE photos SET metadata=metadata||'{\"latitude\":47.0,\"longitude\":8.0}' WHERE file_id=%s",
                       (item["id"],))
    timeline = client.get("/api/photos/timeline?timezone=UTC")
    assert timeline.status_code == 200, timeline.text
    assert timeline.json()["years"][0] == {"year": 2016, "count": 2, "cover_id": photo["id"]}
    assert timeline.json()["memory"] == {"count": 2, "cover_id": photo["id"]}
    places = client.get("/api/photos/places")
    assert [p["cover_id"] for p in places.json()["items"]] == [photo["id"]], places.text


def test_days_without_a_time_are_no_series(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    files = [processed(client, user, name) for name in ("a.png", "b.png")]
    for clock, expected in [("2019-08-04 00:00:00", []), ("2019-08-04 10:00:00", [2])]:
        with connection() as db:
            for item in files:
                db.execute("UPDATE files SET taken=%s WHERE id=%s", (clock, item["id"]))
        series = client.get("/api/photos/series")
        assert [g["count"] for g in series.json()["items"]] == expected, series.text
