"""Synthetic file deliveries into the existing photo import."""

import hashlib
from uuid import uuid4

import pytest
from test_auth import account
from test_photo_import import report
from test_photo_upload import library
from database import connection


def arrival(client, folder, parts=2):
    reply = client.post("/api/photos/imports", json=dict(folder_id=folder, parts=parts))
    assert reply.status_code == 200, reply.text
    return reply.json()


def offer(client, job, name, data, request=None, **extra):
    body = dict(
        folder=job["folder_id"],
        name=name,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        import_id=job["id"],
    )
    return client.post("/api/drive/uploads/" + str(request or uuid4()), json={**body, **extra})


def receive(client, job, name, data):
    reply = offer(client, job, name, data)
    assert reply.status_code == 200, reply.text
    path = "/api/drive/uploads/" + reply.json()["id"]
    chunk = reply.json()["chunk_size"]
    for offset in range(0, len(data), chunk):
        client.put(path, params={"offset": offset}, content=data[offset : offset + chunk]).raise_for_status()
    result = client.post(path + "/finish")
    assert result.status_code == 200, result.text
    return result.json()


def test_receive_privately_and_resume_by_offset():
    client, user = account()
    job = arrival(client, library(client, user))
    assert job["received"] == 0 and job["parts"] == 2
    key = uuid4()
    data = b"test archive"
    begun = offer(client, job, "a.zip", data, key).json()
    assert begun["space_checked"]
    path = "/api/drive/uploads/" + begun["id"]
    client.put(path, params={"offset": 0}, content=data[:4]).raise_for_status()
    assert offer(client, job, "a.zip", data, key).json()["offset"] == 4
    assert report(client, job)["received"] == 0
    client.put(path, params={"offset": 4}, content=data[4:]).raise_for_status()
    for _ in range(2):
        assert client.post(path + "/finish").json()["import_id"] == job["id"]
    assert report(client, job)["received"] == 1
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE author_id=%s", (user["id"],)).fetchone()


def test_receive_checks_actor_destination_and_checksum():
    client, user = account()
    other, who = account()
    job = arrival(client, library(client, user))
    assert offer(other, job, "x", b"x", folder=library(other, who)).status_code in (403, 404)
    assert offer(client, job, "x", b"x", folder=None).status_code in (403, 404, 422)
    path = "/api/drive/uploads/" + offer(client, job, "x", b"x").json()["id"]
    client.put(path, params={"offset": 0}, content=b"y").raise_for_status()
    assert client.post(path + "/finish").status_code in (409, 422)
    assert report(client, job)["received"] == 0


def test_part_space_before_first_byte(monkeypatch):
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_BUDGET_BYTES", "1")
    client, user = account()
    job = arrival(client, library(client, user), 400)
    assert offer(client, job, "a.zip", b"ab").status_code == 507


def test_one_zip_counts_once_and_the_first_choice_does_not_close_the_delivery():
    from test_photo_parts import archive, png, run_import

    client, user = account()
    root = library(client, user)
    job = arrival(client, root)
    one, two, three = (archive((f"{n}.png", png(n, n + 1))) for n in (5, 6, 7))
    receive(client, job, "first.zip", one)
    again = offer(client, job, "first.zip", one, import_path="Kopie/first.zip")
    path = "/api/drive/uploads/" + again.json()["id"]
    client.put(path, params={"offset": 0}, content=one).raise_for_status()
    client.post(path + "/finish").raise_for_status()
    found = report(client, job)
    assert (found["received"], found["missing"], found["parts"]) == (1, 1, 2), found
    receive(client, job, "second.zip", two)
    receive(client, job, "third.zip", three)
    result = run_import(client, job)
    assert (result["received"], result["missing"], result["parts"]) == (3, 0, 3), result
    assert result["counts"]["imported"] == 3 and result["counts"]["duplicate"] == 0 and result["complete"], result


def test_a_damaged_part_can_be_replaced_by_the_intact_one():
    from test_photo_parts import archive, png, run_import

    client, user = account()
    job = arrival(client, library(client, user), 1)
    data = archive(("a.png", png()))
    receive(client, job, "t.zip", data[:-10])
    first = run_import(client, job)
    assert first["unreadable"] == 1 and first["received"] == 0 and not first["complete"], first
    receive(client, job, "t.zip", data)
    result = run_import(client, job)
    assert result["complete"] and result["unreadable"] == 0 and result["counts"]["imported"] == 1, result


def test_identical_loose_files_are_each_accounted_for():
    from test_photo_parts import png, run_import

    client, user = account()
    job = arrival(client, library(client, user))
    for path in ("Jahr/a.png", "Album/a.png"):
        opened = offer(client, job, "a.png", png(), import_path=path)
        url = "/api/drive/uploads/" + opened.json()["id"]
        client.put(url, params={"offset": 0}, content=png()).raise_for_status()
        client.post(url + "/finish").raise_for_status()
    result = run_import(client, job)
    assert result["complete"] and result["counts"]["total"] == 2, result
    assert (result["received"], result["missing"]) == (2, 0)


def test_the_history_says_which_delivery_is_still_open():
    from test_photo_parts import archive, png, run_import

    client, user = account()
    job = arrival(client, library(client, user))
    assert client.get("/api/photos/imports").json()[0]["open"] is True
    receive(client, job, "one.zip", archive(("a.png", png())))
    receive(client, job, "two.zip", archive(("b.png", png(4, 9))))
    assert client.get("/api/photos/imports").json()[0]["open"] is True
    run_import(client, job)
    assert client.get("/api/photos/imports").json()[0]["open"] is False
    # Finished with what had arrived, a delivery does not come back by itself either; a late part opens it again.
    short = arrival(client, job["folder_id"])
    receive(client, short, "one.zip", archive(("c.png", png(6, 11))))
    run_import(client, short, finish_partial=True)
    assert client.get("/api/photos/imports").json()[0]["open"] is False
    receive(client, short, "two.zip", archive(("d.png", png(11, 6))))
    assert client.get("/api/photos/imports").json()[0]["open"] is True


@pytest.mark.parametrize("again", ["one.zip", "one (1).zip"])
def test_a_damaged_part_sent_whole_again_is_the_same_part(again):
    from io import BytesIO
    from zipfile import ZipFile
    from test_photo_parts import archive, png, run_import

    client, user = account()
    job = arrival(client, library(client, user))
    whole = archive(("one.png", png()), ("two.png", png(5, 5)))
    damaged = bytearray(whole)
    with ZipFile(BytesIO(whole)) as z:
        damaged[z.getinfo("two.png").header_offset - 4] ^= 42
    receive(client, job, "one.zip", bytes(damaged))
    assert [i["state"] for i in run_import(client, job)["items"]] == ["failed", "pending"]
    # A browser may number the second download: the entries say it is the same part.
    receive(client, job, again, whole)
    result = run_import(client, job)
    assert (result["received"], result["missing"], result["complete"]) == (1, 1, False), result
    assert (result["counts"]["not_imported"], result["counts"]["imported"]) == (0, 0), result
    assert client.get("/api/photos/imports").json()[0]["open"] is True
    # The part that was missing, under the same name as the first: other entries are another part.
    receive(client, job, "one.zip", archive(("c.png", png(6, 9))))
    result = run_import(client, job)
    counts = result["counts"]
    assert result["complete"] and (result["received"], result["missing"]) == (2, 0), result
    assert (counts["imported"], counts["not_imported"], counts["open"]) == (3, 0, 0), result


def test_a_half_sent_part_keeps_the_delivery_open():
    from test_photo_parts import archive, png, run_import

    client, user = account()
    job = arrival(client, library(client, user))
    receive(client, job, "one.zip", archive(("a.png", png())))
    run_import(client, job, finish_partial=True)

    def still_open():
        return client.get("/api/photos/imports").json()[0]["open"]

    assert still_open() is False
    data = archive(("b.png", png(4, 9)))
    path = "/api/drive/uploads/" + offer(client, job, "two.zip", data).json()["id"]
    client.put(path, params={"offset": 0}, content=data[:20]).raise_for_status()
    assert still_open() is True
    # Given up, it no longer holds the delivery open; sent whole and read, neither does it.
    client.delete(path).raise_for_status()
    assert still_open() is False
    receive(client, job, "two.zip", data)
    run_import(client, job)
    assert still_open() is False
