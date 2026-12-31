import hashlib
from io import BytesIO
from uuid import uuid4

import pytest
from test_photo_arrivals import account, arrival, connection, library, receive, report as run_report
from test_photo_parts import Pipe, archive, png, run_import


def note(name, **more):
    return dict(title=name, photoTakenTime=dict(timestamp="1593604800"), **more)


def paired_delivery(client, root):
    job = arrival(client, root)
    picture = png(19, 9)
    receive(client, job, "part1.zip", archive(("Jahr/IMG(1).png", picture), ("Sommer/IMG.png", picture)))
    staged = run_import(client, job)
    assert staged["missing"] == 1
    with connection() as db:
        key = db.execute(
            "SELECT staged FROM photo_import_items WHERE import_id=%s AND staged IS NOT NULL", (job["id"],)
        ).fetchone()
    receive(
        client,
        job,
        "part2.zip",
        archive(
            (
                "Jahr/IMG.png(1).json",
                note(
                    "IMG.png", description="At sea", favorited=True, geoData={"latitude": 45, "longitude": 9}
                ),
            ),
            (
                "Sommer/Metadaten.json",
                dict(title="Sommer", access="private", date=dict(timestamp="1593604800")),
            ),
        ),
    )
    return job, run_import(client, job), key


def test_cross_part_assignment_and_album_duplicate_keep_the_staged_object():
    client, user = account()
    folder = library(client, user)
    job, result, key = paired_delivery(client, folder)
    assert result["missing"] == 0
    with connection() as db:
        row = db.execute(
            """SELECT f.id, f.storage_key, f.taken, p.metadata, l.caption, a.title, v.user_id
            FROM files f JOIN photos p ON p.file_id=f.id JOIN photo_labels l ON l.family=f.family
            JOIN photo_album_items i ON i.family=f.family JOIN photo_albums a ON a.id=i.album_id
            JOIN file_favorites v ON v.family=f.family WHERE f.author_id=%s""",
            (user["id"],),
        ).fetchone()
        assert row, result
        assert row["storage_key"] == str(key["staged"])
        assert (
            row["caption"] == "At sea" and row["title"] == "Sommer" and str(row["user_id"]) == str(user["id"])
        )
        assert row["taken"].year == 2020 and row["metadata"]["latitude"] == 45
        db.execute(
            "UPDATE photo_labels SET caption='Mine',rating=4 WHERE caption='At sea' AND family=%s",
            (row["id"],),
        )
    _, again, _ = paired_delivery(client, folder)
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM files WHERE author_id=%s AND purpose='user'", (user["id"],)
            ).fetchone()["n"]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) n FROM photo_albums WHERE data_owner=%s", (user["data_owner"],)
            ).fetchone()["n"]
            == 1
        )
        assert db.execute(
            "SELECT 1 FROM photo_labels WHERE family=%s AND rating=4 AND caption='Mine'", (row["id"],)
        ).fetchone()
    assert len([i for i in again["items"] if i["file_id"] and i["mime"] == "image/png"]) == 2


def test_allow_early_finish_add_more_and_never_resurrect_purged_content():
    from test_photo_trash import purge, library as library_id

    client, user = account()
    root = library(client, user)
    job = arrival(client, root)
    data = png(11, 15)
    receive(client, job, "first", archive(("A.png", data)))
    first = run_import(client, job, finish_partial=True)
    assert first["missing"] == 1 and first["items"][0]["state"] == "imported", first
    fid = first["items"][0]["file_id"]
    receive(client, job, "next", archive(("A.png.su.json", note("A.png", description="Late"))))
    late = run_import(client, job)
    assert late["missing"] == 0
    with connection() as db:
        assert (
            db.execute("SELECT caption FROM photo_labels WHERE family=%s", (fid,)).fetchone()["caption"]
            == "Late"
        )
    client.patch(
        "/api/files/" + fid, json=dict(name="A.png", folder_id=root, revision=1, trashed=True)
    ).raise_for_status()
    purge(client, library=library_id(client), all=True)
    other = arrival(client, root, 1)
    receive(client, other, "other.zip", archive(("renamed.png", data)))
    result = run_import(client, other)
    assert result["items"][0]["state"] == "skipped" and "gelöscht" in result["items"][0]["error"]
    assert not client.get("/api/photos").json()["items"]


def test_hold_ambiguous_notes_and_trashed_content():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "data.zip",
        archive(
            ("x.png", png()),
            ("x.png.json", note("x.png", description="one")),
            ("x.png.su.json", note("x.png", description="two")),
            ("gone.png", png(6, 9)),
            ("gone.png.json", note("gone.png", trashed=True)),
            ("ghost.png.json", note("ghost.png")),
        ),
    )
    result = run_import(client, job)
    assert [i["state"] for i in result["items"]] == [
        "imported",
        "pending",
        "pending",
        "skipped",
        "skipped",
        "pending",
    ], result
    assert all(i["error"] or i["notice"] for i in result["items"])
    assert result["items"][3]["error"] == "Im Export als gelöscht markiert, nicht übernommen."


def test_camera_precedes_sidecar_and_archive_is_reported():
    from PIL import Image

    client, user = account()
    job = arrival(client, library(client, user), 1)
    stream = BytesIO()
    tags = Image.Exif()
    tags[34665] = {36867: "2019:08:04 23:30:01"}
    Image.new("RGB", (16, 12), "red").save(stream, "JPEG", exif=tags)
    receive(
        client,
        job,
        "part.zip",
        archive(
            ("a.jpg", stream.getvalue()), ("a.jpg.supplemental-metadata.json", note("a.jpg", archived=True))
        ),
    )
    row = run_import(client, job)["items"][0]
    with connection() as db:
        found = db.execute(
            "SELECT taken,metadata FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE f.id=%s",
            (row["file_id"],),
        ).fetchone()
        assert found["taken"] and found["taken"].year == 2019, (row, found)
        assert not db.execute("SELECT 1 FROM photo_album_items WHERE family=%s", (row["file_id"],)).fetchone()
    assert "Kamera" in row["notice"] and "Archiv" in row["notice"] and not row["error"]


def test_normalization_truncation_and_independent_actor():
    client, user = account()
    root = library(client, user)
    job = arrival(client, root, 1)
    long_name = "Café" + "s" * 60 + ".png"
    receive(
        client,
        job,
        "one",
        archive(
            (long_name, png()),
            ("Cafe\u0301ss.png.supplemental.json", note(long_name, description="Unambiguous")),
            ("other.png", png(9, 9)),
        ),
    )
    result = run_import(client, job)
    assert result["items"][1]["state"] == "imported"
    with connection() as db:
        assert (
            db.execute(
                "SELECT caption FROM photo_labels WHERE family=%s", (result["items"][0]["file_id"],)
            ).fetchone()["caption"]
            == "Unambiguous"
        )
    fid = result["items"][0]["file_id"]
    client.patch(
        "/api/files/" + fid, json=dict(name=long_name, folder_id=root, revision=1, trashed=True)
    ).raise_for_status()
    repeat = arrival(client, root, 1)
    receive(client, repeat, "new", archive((long_name, png())))
    assert run_import(client, repeat)["items"][0]["state"] == "skipped"
    other, person = account()
    fresh = arrival(other, library(other, person), 1)
    receive(other, fresh, "same", archive((long_name, png())))
    assert run_import(other, fresh)["items"][0]["state"] == "imported"


def test_known_original_is_not_stored_again_and_duplicate_gets_verified():
    client, user = account()
    root = library(client, user)
    content = png(16, 21)
    data = archive(("a.png", content))
    first = arrival(client, root, 1)
    receive(client, first, "one", data)
    saved = run_import(client, first)["items"][0]["file_id"]
    assert saved and client.get("/api/files/" + saved + "/content").content == content
    repeat = arrival(client, root)
    receive(client, repeat, "one", data)
    run_import(client, repeat)
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM photo_import_items WHERE import_id=%s AND staged IS NOT NULL", (repeat["id"],)
        ).fetchone()
    assert run_import(client, repeat, finish_partial=True)["items"][0]["file_id"] == saved


def kept(fid):
    with connection() as db:
        return db.execute(
            "SELECT taken,metadata FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE f.id=%s", (fid,)
        ).fetchone()


def notes_of(result):
    return [i["state"] for i in result["items"] if i["mime"] == "application/json"]


def test_a_note_reaches_a_photo_that_is_in_lumen_already():
    from native_worker import execute
    from test_photos import configure, start, upload

    client, user = account()
    root = library(client, user)
    owner = user["data_owner"]
    place = dict(latitude=45, longitude=9)
    # Published by an early finish, the note comes with the second part.
    early = arrival(client, root)
    receive(client, early, "one.zip", archive(("a.png", png(21, 11))))
    first = run_import(client, early, finish_partial=True)
    receive(client, early, "two.zip", archive(("a.png.json", note("a.png", geoData=place))))
    late = run_import(client, early)
    found = kept(first["items"][0]["file_id"])
    assert found["taken"] and found["taken"].year == 2020 and found["metadata"]["latitude"] == 45, (late, found)
    assert notes_of(late) == ["imported"], late
    # There before the import: once with its Photos row made, once without.
    assert configure(client, owner) == root
    for name, data, made in (("b.png", png(13, 31), True), ("c.png", png(31, 13), False)):
        photo = upload(client, owner, name, data)
        if made:
            execute(start(client, photo).json()["id"])
        job = arrival(client, root, 1)
        receive(client, job, "n.zip", archive((name, data), (name + ".json", note(name, geoData=place))))
        result = run_import(client, job)
        found = kept(photo["id"])
        assert found["taken"] and found["taken"].year == 2020 and found["metadata"]["latitude"] == 45, (
            name,
            result,
            found,
        )
        assert [i["state"] for i in result["items"]] == ["duplicate", "imported"], result
    # Nothing left to add: the note is not counted as taken over, and nothing is replaced.
    again = arrival(client, root, 1)
    other = note("c.png", geoData=dict(latitude=1, longitude=2))
    other["photoTakenTime"] = dict(timestamp="1262304000")
    receive(client, again, "n.zip", archive(("c.png", png(31, 13)), ("c.png.json", other)))
    result = run_import(client, again)
    assert notes_of(result) == ["duplicate"] and result["counts"]["imported"] == 0, result
    found = kept(photo["id"])
    assert found["taken"].year == 2020 and found["metadata"]["latitude"] == 45


def test_a_living_original_counts_before_trash_and_deletion():
    from test_photo_trash import purge, library as library_id
    from test_photos import configure, upload

    client, user = account()
    root = library(client, user)
    owner = user["data_owner"]
    assert configure(client, owner) == root
    data = png(12, 23)
    one, two = upload(client, owner, "one.png", data), upload(client, owner, "two.png", data)

    def trash(file):
        body = dict(name=file["name"], folder_id=root, revision=file["revision"], trashed=True)
        client.patch("/api/files/" + file["id"], json=body).raise_for_status()

    def again():
        job = arrival(client, root, 1)
        receive(client, job, "x.zip", archive(("x.png", data), ("x.png.json", note("x.png", description="Both"))))
        return run_import(client, job)["items"][0]

    def caption(file):
        with connection() as db:
            row = db.execute("SELECT caption FROM photo_labels WHERE family=%s", (file["id"],)).fetchone()
            return row and row["caption"]

    trash(one)
    row = again()
    assert row["state"] == "duplicate" and caption(two) == "Both", row
    purge(client, library=library_id(client), files=[one["id"]])
    row = again()
    assert row["state"] == "duplicate", row
    trash(two)
    purge(client, library=library_id(client), files=[two["id"]])
    assert again()["error"] == "Dieses Foto wurde endgültig gelöscht."
    upload(client, owner, "back.png", data)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photo_import_exclusions WHERE owner_user_id=%s", (user["id"],)).fetchone()
    assert again()["state"] == "duplicate"


def test_nothing_of_a_note_stays_after_deleting_or_locking_the_photo():
    from test_photo_locked import config, envelope
    from test_photo_trash import purge, library as library_id

    client, user = account()
    root = library(client, user)
    job = arrival(client, root, 1)
    facts = dict(description="Secret words", geoData=dict(latitude=45, longitude=9), people=[{"name": "Somebody"}])
    receive(
        client,
        job,
        "s.zip",
        archive(
            ("hidden.png", png(14, 15)),
            ("hidden.png.json", note("hidden.png", **facts)),
            ("sealed.png", png(15, 14)),
            ("sealed.png.json", note("sealed.png", **facts)),
            ("both.png", png(17, 16)),
            ("both.png.json", note("both.png", **facts)),
            ("both.png.su.json", note("both.png", description="Secret other")),
        ),
    )
    result = run_import(client, job)
    files = {i["path"]: i["file_id"] for i in result["items"] if i["mime"] == "image/png"}
    for name in ("hidden.png", "both.png"):
        file = client.get("/api/files/" + files[name]).json()
        client.patch(
            "/api/files/" + file["id"], json=dict(name=name, folder_id=root, revision=file["revision"], trashed=True)
        ).raise_for_status()
    purge(client, library=library_id(client), files=[files["hidden.png"], files["both.png"]])
    client.post("/api/photos/locked", json=config()).raise_for_status()
    route = "/api/photos/locked/assets/" + str(uuid4())
    client.put(route, content=envelope(), headers={"Content-Type": "application/octet-stream"}).raise_for_status()
    file = client.get("/api/files/" + files["sealed.png"]).json()
    client.post(
        route + "/move-in", json=dict(source_id=file["id"], revision=file["revision"], sha256=file["sha256"])
    ).raise_for_status()
    with connection() as db:
        rows = db.execute("SELECT * FROM photo_import_items WHERE import_id=%s", (job["id"],)).fetchall()
        left = str([(r["path"], r["facts"], r["sha256"]) for r in rows])
        assert "Secret" not in left and "Somebody" not in left and "45" not in str([r["facts"] for r in rows]), left
        assert all(r["path"] == "—" for r in rows), left
        assert any(r["error"] == "In den gesperrten Ordner gelegt." for r in rows), [r["error"] for r in rows]
        hashes = {
            r["sha256"] for r in db.execute("SELECT sha256 FROM photo_import_exclusions WHERE owner_user_id=%s", (user["id"],))
        }
    assert file["sha256"] not in hashes and len(hashes) == 2


def test_a_later_part_does_not_undo_what_the_person_changed():
    client, user = account()
    job, result, _ = paired_delivery(client, library(client, user))
    fid = result["items"][0]["file_id"]
    with connection() as db:
        db.execute("DELETE FROM photo_album_items WHERE family=%s", (fid,))
        db.execute("DELETE FROM file_favorites WHERE family=%s", (fid,))
    receive(client, job, "part3.zip", archive(("new.png", png(8, 9))))
    later = run_import(client, job)
    assert later["counts"]["imported"] == result["counts"]["imported"] + 1, later
    with connection() as db:
        assert not db.execute("SELECT 1 FROM photo_album_items WHERE family=%s", (fid,)).fetchone()
        assert not db.execute("SELECT 1 FROM file_favorites WHERE family=%s", (fid,)).fetchone()


def test_one_defective_or_oversized_file_does_not_stop_the_others(monkeypatch):
    import os
    from pathlib import Path
    from test_photos import configure, upload

    client, user = account()
    root = library(client, user)
    owner = user["data_owner"]
    assert configure(client, owner) == root
    broken = png(22, 23)
    photo = upload(client, owner, "broken.png", broken)
    with connection() as db:
        key = db.execute("SELECT coalesce(storage_key,id::text) AS key FROM files WHERE id=%s", (photo["id"],)).fetchone()
    (Path(os.environ["LUMEN_DATA"]) / "files" / key["key"]).write_bytes(b"x" * len(broken))
    job = arrival(client, root, 1)
    receive(client, job, "d.zip", archive(("broken.png", broken), ("fine.png", png(23, 22))))
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", "100000")
    huge = arrival(client, root, 1)
    receive(client, huge, "h.zip", archive(("huge.png", b"\x89PNG\r\n\x1a\n" + bytes(200000)), ("small.png", png(5, 7))))
    result = run_import(client, huge)
    assert [i["state"] for i in result["items"]] == ["failed", "imported"], result
    result = run_import(client, job)
    assert [i["state"] for i in result["items"]] == ["pending", "imported"] and result["items"][0]["error"], result


def test_an_assignment_gives_way_between_pictures_and_ends_with_the_whole_receipt(isolated_database):
    import os
    from pathlib import Path

    import native_worker
    from test_photo_import import start
    from test_photos import upload

    first, person = account()
    second, other = account()
    root = library(first, person)
    # What stays open must not be taken up again turn after turn: an original that cannot be read back ...
    broken = png(22, 23)
    held = upload(first, person["data_owner"], "held.png", broken)
    with connection() as db:
        key = db.execute("SELECT coalesce(storage_key,id::text) AS key FROM files WHERE id=%s", (held["id"],)).fetchone()
    (Path(os.environ["LUMEN_DATA"]) / "files" / key["key"]).write_bytes(b"x" * len(broken))
    job = arrival(first, root)
    receive(
        first,
        job,
        "one.zip",
        archive(
            ("Meer/Metadaten.json", dict(title="Meer", access="private", date=dict(timestamp="1593604800"))),
            *((f"Meer/{n}.png", png(16, 8 + n)) for n in range(6)),
            ("Meer/0.png.json", note("0.png", description="Kept")),
            ("held.png", broken),
            # ... and two notes that disagree about one picture.
            ("A/x.png", png(3, 4)),
            ("B/x.png", png(3, 4)),
            ("A/x.png.json", note("x.png", description="one")),
            ("B/x.png.json", note("x.png", description="two")),
        ),
    )
    run_import(first, job)  # read, not assigned: a part is missing

    def waiter():
        short = arrival(second, library(second, other), 1)
        receive(second, short, "one.zip", archive(("w.png", png(9, 21))))
        return start(second, short)

    def turn():
        native_worker.dispatch()
        native_worker.step("drain:photo-previews")

    def row(task):
        with connection() as db:
            return db.execute("SELECT state,generation FROM tasks WHERE id=%s", (task["id"],)).fetchone()

    reply = first.post(
        "/api/photos/imports/" + job["id"] + "/start", json={"request_id": str(uuid4()), "finish_partial": True}
    )
    assert reply.status_code == 200, reply.text
    ahead, behind = reply.json(), waiter()
    with connection() as db:
        native_worker.apply_schema(db)
    turn()
    assert (row(behind)["state"], row(ahead)["state"]) == ("completed", "queued")
    with connection() as db:
        left = db.execute(
            "SELECT count(*) AS n FROM photo_import_items WHERE import_id=%s AND role='media' AND state='pending'",
            (job["id"],),
        ).fetchone()["n"]
    assert left > 1, "the other photo work ran only after every picture was assigned"
    # A part that arrives between two turns is assigned too, wherever its pictures sort.
    receive(first, job, "two.zip", archive(*((f"Meer/late{n}.png", png(24, 8 + n)) for n in range(4))))
    for _ in range(80):
        if row(ahead)["state"] != "queued":
            break
        waiter()
        turn()
    assert row(ahead)["state"] == "completed", row(ahead)
    result = run_report(first, job)
    items = {i["path"]: i for i in result["items"]}
    pictures = [f"Meer/{n}.png" for n in range(6)] + [f"Meer/late{n}.png" for n in range(4)]
    assert [items[p]["state"] for p in pictures] == ["imported"] * 10, result
    assert items["Meer/Metadaten.json"]["state"] == "imported", items["Meer/Metadaten.json"]
    for path in ("A/x.png.json", "B/x.png.json"):
        assert (items[path]["state"], items[path]["error"]) == ("pending", "Keine eindeutige Zuordnung."), items[path]
    assert items["held.png"]["state"] == "pending" and items["held.png"]["error"], items["held.png"]
    with connection() as db:
        album = db.execute(
            """SELECT count(*) AS n FROM photo_album_items i JOIN photo_albums a ON a.id=i.album_id
            WHERE a.data_owner=%s AND a.title='Meer'""",
            (person["data_owner"],),
        ).fetchone()["n"]
        files = db.execute(
            "SELECT count(*) AS n FROM files WHERE author_id=%s AND purpose='user'", (person["id"],)
        ).fetchone()["n"]
        caption = db.execute(
            "SELECT caption FROM photo_labels WHERE family=%s", (items["Meer/0.png"]["file_id"],)
        ).fetchone()
    # Ten pictures of the album, the one of the two notes and the original that was there.
    assert (album, files, caption["caption"]) == (10, 12, "Kept")
    # Nothing is left to go on from once it ended.
    with connection() as db:
        assert db.execute("SELECT resume FROM photo_imports WHERE id=%s", (job["id"],)).fetchone()["resume"] is None


@pytest.mark.parametrize("between", [True, False])
@pytest.mark.parametrize(
    "broken,listed,chosen",
    [
        ("Sommer/a.png", False, False),
        ("Sommer/a.png.json", False, False),
        ("Sommer/Metadaten.json", False, False),
        ("Sommer/Metadaten.json", False, True),
        ("Sommer/a.png", True, False),
    ],
)
def test_a_part_sent_whole_again_brings_what_its_damaged_copy_lacked(broken, listed, chosen, between):
    from zipfile import ZipFile

    client, user = account()
    body = dict(folder_id=library(client, user), parts=1)
    if chosen:
        body["album_id"] = client.post("/api/photos/albums", json=dict(title="Mine")).json()["id"]
    reply = client.post("/api/photos/imports", json=body)
    assert reply.status_code == 200, reply.text
    job = reply.json()
    entries = [
        ("Sommer/a.png", png(7, 9)),
        ("Sommer/a.png.json", note("a.png", description="First")),
        ("Sommer/Metadaten.json", dict(title="Sommer", access="private", date=dict(timestamp="1593604800"))),
        ("Sommer/b.png", png(9, 7)),
        ("Sommer/b.png.json", note("b.png", description="Second")),
        ("Sommer/gone.png", png(11, 5)),
        ("Sommer/gone.png.json", note("gone.png", trashed=True)),
        ("Sommer/readme.txt", b"no picture"),
    ]
    whole = archive(*entries, stream=Pipe() if listed else None)
    names = [name for name, _ in entries]
    damaged = bytearray(whole)
    if listed:  # only the directory has the checksum, and it is wrong there: the two copies do not list the same
        at = -1
        for _ in range(names.index(broken) + 1):
            at = damaged.index(b"PK\x01\x02", at + 1)
        damaged[at + 16] ^= 42
    else:
        with ZipFile(BytesIO(whole)) as z:
            damaged[z.getinfo(names[names.index(broken) + 1]).header_offset - 4] ^= 42
    receive(client, job, "one.zip", bytes(damaged))
    if between:
        first = {i["path"]: i["state"] for i in run_import(client, job)["items"]}
        assert first[broken] == "failed" and first["Sommer/b.png"] == "imported", first
    receive(client, job, "one (1).zip", whole)
    for _ in range(2):  # sent once more it changes nothing
        result = run_import(client, job)
        kept = [i for i in result["items"] if i["state"] != "failed"]
        assert {i["path"] for i in kept} == set(names), result
        if not listed:
            assert len(result["items"]) == len(names), result
        for item in kept:
            left = "gone" in item["path"] or "readme" in item["path"]
            assert item["state"] in (("skipped",) if left else ("imported", "duplicate")), item
        # With a wrong directory it does not count as the same part: then the receipt goes on naming the damaged one.
        assert result["damaged"] == int(listed) and result["complete"] != listed, result
        assert result["counts"]["open"] == 0, result
        with connection() as db:
            rows = db.execute(
                """SELECT f.name,f.taken,l.caption,array_agg(a.title ORDER BY a.title) AS albums FROM files f
                LEFT JOIN photo_labels l ON l.family=f.family LEFT JOIN photo_album_items i ON i.family=f.family
                LEFT JOIN photo_albums a ON a.id=i.album_id
                WHERE f.author_id=%s AND f.purpose='user' GROUP BY f.id,l.caption ORDER BY f.name""",
                (user["id"],),
            ).fetchall()
        albums = ["Mine", "Sommer"] if chosen else ["Sommer"]
        assert [(r["name"], r["caption"], r["albums"], r["taken"] and r["taken"].year) for r in rows] == [
            ("a.png", "First", albums, 2020),
            ("b.png", "Second", albums, 2020),
        ], rows
        receive(client, job, "one (2).zip", whole)


def broken(whole, name):
    """The part with one damaged entry: its checksum no longer fits."""
    from zipfile import ZipFile

    with ZipFile(BytesIO(whole)) as z:
        entry = z.getinfo(name)
        after = entry.header_offset + 30 + len(entry.filename.encode()) + 20 + entry.compress_size
    damaged = bytearray(whole)
    damaged[after - 4] ^= 42
    return bytes(damaged)


def sleeve(title):
    return dict(title=title, access="private", date=dict(timestamp="1593604800"))


def albums_of(fid):
    with connection() as db:
        return [
            r["title"]
            for r in db.execute(
                """SELECT a.title FROM photo_album_items i JOIN photo_albums a ON a.id=i.album_id
                WHERE i.family=%s ORDER BY a.title""",
                (fid,),
            ).fetchall()
        ]


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("chosen", [False, True])
def test_a_late_album_file_reaches_a_picture_lumen_already_had(own, chosen):
    client, user = account()
    root = library(client, user)
    before = arrival(client, root, 1)
    entries = [("Eigenes/a.png", png(7, 9))] + [("Eigenes/Metadaten.json", sleeve("Own"))] * own
    receive(client, before, "before.zip", archive(*entries))
    fid = run_import(client, before)["items"][0]["file_id"]
    body = dict(folder_id=root, parts=1)
    if chosen:
        body["album_id"] = client.post("/api/photos/albums", json=dict(title="Mine")).json()["id"]
    job = client.post("/api/photos/imports", json=body).json()
    whole = archive(
        ("Jahr/a.png", png(7, 9)),
        ("Jahr/Metadaten.json", sleeve("Jahr")),
        ("Sommer/a.png", png(7, 9)),
        ("Sommer/Metadaten.json", sleeve("Sommer")),
        ("Sommer/last.txt", b"no picture"),
    )
    receive(client, job, "one.zip", broken(whole, "Sommer/Metadaten.json"))
    first = run_import(client, job)
    assert first["damaged"] == 1 and not first["complete"], first
    assert albums_of(fid) == (["Own"] if own else ["Jahr"] + ["Mine"] * chosen), first
    receive(client, job, "one (1).zip", whole)
    result = run_import(client, job)
    assert result["complete"] and result["counts"]["open"] == 0, result
    # Albums of its own stay as they are, and the receipt says so.
    assert albums_of(fid) == (["Own"] if own else ["Jahr"] + ["Mine"] * chosen + ["Sommer"]), result
    notices = {i["path"]: (i["state"], i["notice"]) for i in result["items"] if "Metadaten" in i["path"]}
    said = ("duplicate", "Vorhandene Alben behalten.") if own else ("imported", "")
    assert notices == {"Jahr/Metadaten.json": said, "Sommer/Metadaten.json": said}, result


def test_a_picture_taken_out_of_its_album_stays_out_when_it_arrives_again():
    client, user = account()
    job = arrival(client, library(client, user))
    entries = [("Sommer/a.png", png(7, 9)), ("Sommer/Metadaten.json", sleeve("Sommer"))]
    receive(client, job, "one.zip", archive(*entries))
    fid = run_import(client, job, finish_partial=True)["items"][0]["file_id"]
    assert albums_of(fid) == ["Sommer"]
    with connection() as db:
        db.execute("DELETE FROM photo_album_items WHERE family=%s", (fid,))
    receive(client, job, "two.zip", archive(*entries, ("Sommer/b.png", png(5, 8))))
    result = run_import(client, job)
    assert result["complete"] and result["counts"]["open"] == 0, result
    other = next(i["file_id"] for i in result["items"] if i["path"] == "Sommer/b.png")
    assert (albums_of(fid), albums_of(other)) == ([], ["Sommer"]), result


def test_a_damaged_copy_does_not_take_the_place_of_what_the_whole_one_said():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    whole = archive(
        ("gone.png", png(4, 4)),
        ("gone.png.json", note("gone.png", trashed=True)),
        ("last.txt", b"no picture"),
    )
    receive(client, job, "one.zip", whole)
    first = run_import(client, job)
    receive(client, job, "one (1).zip", broken(whole, "gone.png.json"))
    result = run_import(client, job)
    assert result["complete"] and result["damaged"] == 0, result
    said = [{(i["path"], i["state"], i["error"]) for i in r["items"]} for r in (first, result)]
    assert said[0] == said[1] and len(result["items"]) == 3, result
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM files WHERE author_id=%s AND purpose='user'", (user["id"],)
        ).fetchone()


def test_a_content_of_the_wrong_kind_is_not_damage():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(client, job, "one.zip", archive(("c.jpg", b"neither picture nor note"), ("d.json", b"not json {")))
    result = run_import(client, job)
    assert result["damaged"] == 0 and result["complete"], result
    assert [(i["state"], i["error"]) for i in result["items"]] == [
        ("failed", "Dateiinhalt passt nicht zum Bildformat."),
        ("skipped", "Dieses Dateiformat wird nicht unterstützt."),
    ], result


def test_damage_behind_a_wrong_beginning_is_still_damage():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    # Longer than what is looked at first, and not compressible: the damage shows only further on.
    noise = b"".join(hashlib.sha256(bytes([n])).digest() for n in range(200))
    receive(client, job, "one.zip", broken(archive(("e.jpg", noise), ("last.txt", b"no picture")), "e.jpg"))
    result = run_import(client, job)
    assert result["items"][0]["error"] == "Der Eintrag ist beschädigt oder unvollständig.", result
    assert result["damaged"] == 1 and not result["complete"], result


def test_an_album_file_without_a_photo_says_that_none_was_added():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(("a.png", png(3, 7)), ("Leer/Metadaten.json", sleeve("Leer")), ("ghost.png.json", note("ghost.png"))),
    )
    result = run_import(client, job)
    said = {i["path"]: (i["state"], i["error"]) for i in result["items"]}
    assert said["Leer/Metadaten.json"] == ("pending", "Kein Foto in dieses Album übernommen."), result
    assert said["ghost.png.json"] == ("pending", "Das zugehörige Bild fehlt in diesem Import."), result


def caption_of(fid):
    with connection() as db:
        row = db.execute("SELECT caption FROM photo_labels WHERE family=%s", (fid,)).fetchone()
        return row and row["caption"]


def test_a_living_note_counts_before_one_marked_deleted():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(
            ("Jahr/a.png", png(7, 9)),
            ("Jahr/a.png.json", note("a.png", description="Kept")),
            ("Alt/a.png", png(7, 9)),
            ("Alt/a.png.json", note("a.png", trashed=True)),
        ),
    )
    result = run_import(client, job)
    fid = result["items"][0]["file_id"]
    assert fid and caption_of(fid) == "Kept", result


def test_a_living_note_that_comes_after_the_deleted_one_still_speaks():
    client, user = account()
    root = library(client, user)
    before = arrival(client, root, 1)
    receive(client, before, "before.zip", archive(("phone.png", png(7, 9))))
    fid = run_import(client, before)["items"][0]["file_id"]
    job = arrival(client, root)
    receive(client, job, "one.zip", archive(("Alt/a.png", png(7, 9)), ("Alt/a.png.json", note("a.png", trashed=True))))
    run_import(client, job, finish_partial=True)
    receive(
        client,
        job,
        "two.zip",
        archive(("Neu/a.png", png(7, 9)), ("Neu/a.png.json", note("a.png", description="Alive", favorited=True))),
    )
    result = run_import(client, job)
    with connection() as db:
        row = db.execute(
            """SELECT l.caption,v.user_id FROM photo_labels l LEFT JOIN file_favorites v ON v.family=l.family
            WHERE l.family=%s""",
            (fid,),
        ).fetchone()
    assert row and row["caption"] == "Alive" and str(row["user_id"]) == str(user["id"]), result
    states = {i["path"]: i["state"] for i in result["items"]}
    assert states["Neu/a.png.json"] == "imported" and result["counts"]["open"] == 0, result


def test_a_whole_note_counts_before_what_is_left_of_a_skipped_one():
    from test_photos import configure, upload

    client, user = account()
    root = library(client, user)
    assert configure(client, user["data_owner"]) == root
    photo = upload(client, user["data_owner"], "a.png", png(7, 9))
    body = dict(name="a.png", folder_id=root, revision=photo["revision"], trashed=True)
    trashed = client.patch("/api/files/" + photo["id"], json=body)
    trashed.raise_for_status()
    job = arrival(client, root, 1)

    def send(part, folder, said):
        entries = ((folder + "/a.png", png(7, 9)), (folder + "/a.png.json", note("a.png", description=said)))
        receive(client, job, part, archive(*entries))
        return run_import(client, job)

    assert [i["state"] for i in send("one.zip", "Jahr", "Old")["items"]] == ["skipped", "skipped"]
    restored = dict(body, revision=trashed.json()["revision"], trashed=False)
    client.patch("/api/files/" + photo["id"], json=restored).raise_for_status()
    result = send("two.zip", "Sommer", "At sea")
    assert caption_of(photo["id"]) == "At sea", result


def test_the_row_that_brought_the_original_is_the_imported_one():
    from photo_fixtures import shared_library
    from test_photos import configure, upload

    client, _ = account()
    project = shared_library(client)
    root = configure(client, project)
    photo = upload(client, project, "a.png", png(7, 9))
    job = arrival(client, root)
    receive(client, job, "one.zip", archive(("Jahr/a.png", png(7, 9))))
    run_import(client, job)  # read while the photo is there: this copy brings no bytes
    upload(client, project, "a.png", png(9, 7), replaces=photo["id"])
    receive(client, job, "two.zip", archive(("Sommer/a.png", png(7, 9))))
    result = run_import(client, job)
    assert [(i["path"], i["state"]) for i in result["items"]] == [
        ("Jahr/a.png", "duplicate"),
        ("Sommer/a.png", "imported"),
    ], result


def test_a_run_that_gave_way_after_its_last_picture_still_ends_the_assignment(isolated_database):
    import native_worker
    from test_photo_import import start

    first, person = account()
    second, other = account()
    job = arrival(first, library(first, person), 1)
    receive(first, job, "one.zip", archive(("a.png", png(16, 8))))
    # A slow publication: the run has then worked long enough to give way behind its only picture.
    with connection() as db:
        db.execute(
            """CREATE FUNCTION slow() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN PERFORM pg_sleep(0.5); RETURN NEW; END';
            CREATE TRIGGER slow BEFORE INSERT ON files FOR EACH ROW WHEN (NEW.purpose='user') EXECUTE FUNCTION slow()"""
        )
    ahead = start(first, job)
    with connection() as db:
        native_worker.apply_schema(db)
    places = []
    for n in range(10):
        short = arrival(second, library(second, other), 1)
        receive(second, short, "one.zip", archive(("w.png", png(9, 21 + n))))
        start(second, short)
        native_worker.dispatch()
        native_worker.step("drain:photo-previews")
        with connection() as db:
            state = db.execute("SELECT state FROM tasks WHERE id=%s", (ahead["id"],)).fetchone()["state"]
            places.append(db.execute("SELECT resume FROM photo_imports WHERE id=%s", (job["id"],)).fetchone()["resume"])
        if state != "queued":
            break
    assert state == "completed" and any(places), (state, places)
    assert places[-1] is None, places


def test_the_chosen_album_is_not_offered_again_by_an_album_file_of_its_title():
    client, user = account()
    root = library(client, user)
    chosen = client.post("/api/photos/albums", json=dict(title="Sommer")).json()["id"]
    job = client.post("/api/photos/imports", json=dict(folder_id=root, parts=1, album_id=chosen)).json()
    receive(client, job, "one.zip", archive(("Sommer/a.png", png(7, 9))))
    fid = run_import(client, job)["items"][0]["file_id"]
    assert albums_of(fid) == ["Sommer"]
    with connection() as db:
        db.execute("DELETE FROM photo_album_items WHERE family=%s", (fid,))
    receive(client, job, "two.zip", archive(("Sommer/Metadaten.json", sleeve("Sommer"))))
    result = run_import(client, job)
    assert albums_of(fid) == [] and result["counts"]["open"] == 0, result


def test_a_delivery_goes_on_without_a_chosen_album_that_is_gone():
    client, user = account()
    root = library(client, user)
    album = client.post("/api/photos/albums", json=dict(title="Mine")).json()
    job = client.post("/api/photos/imports", json=dict(folder_id=root, parts=1, album_id=album["id"])).json()
    receive(client, job, "one.zip", archive(("a.png", png(7, 9))))
    client.delete("/api/photos/albums/" + album["id"], params={"revision": album["revision"]}).raise_for_status()
    result = run_import(client, job)
    row = result["items"][0]
    assert row["state"] == "imported" and albums_of(row["file_id"]) == [], result
