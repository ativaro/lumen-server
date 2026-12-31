from native_worker import execute
from test_photo_arrivals import account, arrival, connection, library, offer, receive, report
from test_photo_parts import archive, png, run_import, start


def test_receipt_balances_and_reports_every_file():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(("a.png", png()), ("b.png", png()), ("bad.png", b"none"), ("file.bin", b"x")),
    )
    result = run_import(client, job)
    assert result["counts"] == dict(
        imported=1, duplicate=1, not_imported=1, open=0, total=3, incomplete=0, other=1, other_unused=1
    ), result
    assert all(i["part_name"] == "one.zip" for i in result["items"])
    assert [
        i["path"]
        for i in client.get("/api/photos/imports/" + job["id"] + "?problems=true").json()["items"]
        if i["state"] == "failed"
    ] == ["bad.png"]
    assert run_import(client, job)["counts"] == result["counts"]


def test_receipt_scale_with_second_person(isolated_database, rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from statistics import median
    from time import monotonic
    from test_rust_api import auth

    client, user = account()
    other, _ = account()
    job = arrival(client, library(client, user), 2)
    rows = 100000
    receive(client, job, "scale.zip", archive(*((f"notes/{i}.txt", b"other") for i in range(rows))))
    headers = auth(other)

    def latency():
        times = []
        for _ in range(20):
            t = monotonic()
            rust_server.get("/api/photos?limit=2", headers=headers).raise_for_status()
            times.append(round((monotonic() - t) * 1000, 2))
        return median(times), sorted(times)[18], max(times)

    before = latency()
    task = start(client, job)
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(execute, task["id"])
        from time import sleep

        with connection() as db:
            while (
                not work.done()
                and not db.execute(
                    "SELECT 1 FROM photo_import_items WHERE import_id=%s LIMIT 1", (job["id"],)
                ).fetchone()
            ):
                sleep(0.02)
        assert not work.done()
        during = latency()
        assert not work.done()
        work.result()
    print("PHOTO_LATENCY median/p95/max ms before", before, "during", during)
    result = report(client, job)
    assert result["counts"]["other"] == rows and result["counts"]["other_unused"] == rows, result["task"]
    assert len(result["items"]) == 100 and result["next_cursor"] == 99
    page = client.get("/api/photos/imports/" + job["id"] + "?after=99899").json()
    assert (
        len(page["items"]) == 100 and page["items"][-1]["position"] == 99999 and page["next_cursor"] is None
    )


def test_missing_and_unreadable_parts_never_claim_completeness():
    client, user = account()
    job = arrival(client, library(client, user), 3)
    receive(client, job, "damaged.zip", b"PK\x03\x04")
    receive(client, job, "valid.zip", archive(("a.png", png())))
    result = run_import(client, job, finish_partial=True)
    assert result["missing"] == 2 and result["unreadable"] == 1
    assert not result["complete"]
    assert result["counts"]["total"] == 1
    assert result["part_errors"][0]["name"] == "damaged.zip" and result["part_errors"][0]["error"]


def test_loose_files_and_history_keep_their_relative_paths():
    client, user = account()
    root = library(client, user)
    job = arrival(client, root, 2)
    from test_photo_arrivals import offer
    import json
    from test_photo_assignment import note

    for name, data in [
        ("a.png", png()),
        ("a.png.json", json.dumps(note("a.png", description="Wind")).encode()),
    ]:
        opened = offer(client, job, name, data, import_path="Reise/" + name)
        assert opened.status_code == 200, opened.text
        path = "/api/drive/uploads/" + opened.json()["id"]
        client.put(path, params={"offset": 0}, content=data).raise_for_status()
        client.post(path + "/finish").raise_for_status()
    result = run_import(client, job)
    assert result["complete"] and result["counts"]["imported"] == 1 and result["counts"]["other"] == 1
    assert result["items"][0]["path"] == "Reise/a.png"
    assert result["items"][0]["target_name"] == "a.png"
    newer = arrival(client, root, 1)
    history = client.get("/api/photos/imports?before=" + newer["id"]).json()
    assert history[0]["id"] == job["id"]


def test_uncertain_matches_stay_open_even_with_a_complete_inventory():
    from test_photo_assignment import note

    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "ambiguous.zip",
        archive(
            ("lake.png", png()),
            ("lake.png.json", note("lake.png", description="One")),
            ("lake.png.su.json", note("lake.png", description="Two")),
        ),
    )
    result = run_import(client, job)
    assert result["complete"] and result["counts"]["total"] == 1 and result["counts"]["other"] == 2
    assert result["counts"]["open"] == 0 and result["counts"]["not_imported"] == 0
    assert all(item["state"] == "pending" and item["error"] for item in result["items"][1:])
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM photo_labels WHERE family=%s", (result["items"][0]["file_id"],)
        ).fetchone()


def test_previous_album_membership_survives_a_different_destination():
    from test_photo_assignment import paired_delivery

    client, user = account()
    root = library(client, user)
    _, original, _ = paired_delivery(client, root)
    file = original["items"][0]["file_id"]
    target = client.post("/api/photos/albums", json={"title": "Other"}).json()["id"]
    job = client.post("/api/photos/imports", json={"folder_id": root, "parts": 1, "album_id": target}).json()
    receive(client, job, "again.zip", archive(("same.png", png(19, 9))))
    result = run_import(client, job)
    assert result["items"][0]["state"] == "duplicate"
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM photo_album_items WHERE family=%s", (file,)).fetchone()["n"]
            == 1
        )


def test_receipt_counts_photos_and_videos_not_files():
    from test_photo_assignment import note

    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(
            ("a.png", png()),
            ("a.png.json", note("a.png")),
            ("b.png", png(5, 6)),
            ("broken.jpg", b"<html>"),
            ("list.csv", b"a,b"),
        ),
    )
    result = run_import(client, job)
    assert result["counts"] == dict(
        imported=2, duplicate=0, not_imported=1, open=0, total=3, incomplete=0, other=2, other_unused=1
    ), result
    marked = client.get("/api/photos/imports/" + job["id"] + "?problems=true").json()["items"]
    assert [i["path"] for i in marked] == ["broken.jpg", "list.csv"]
    # Nothing is left to do: no action is offered.
    assert [result[k] for k in ("resumable", "finishable", "discardable")] == [False, False, False]


def test_receipt_names_a_gap_in_the_numbered_parts_and_a_picture_that_is_missing():
    from test_photo_assignment import note

    client, user = account()
    job = arrival(client, library(client, user), 2)
    receive(client, job, "takeout-001.zip", archive(("a.png", png())))
    receive(client, job, "takeout-003.zip", archive(("gone.png.json", note("gone.png"))))
    result = run_import(client, job)
    assert result["gaps"] == ["takeout-002.zip"] and result["missing"] == 0 and not result["complete"]
    assert result["orphans"] == 1
    assert result["items"][1]["error"] == "Das zugehörige Bild fehlt in diesem Import."


def test_receipt_offers_only_actions_that_do_something():
    client, user = account()
    job = arrival(client, library(client, user), 3)
    receive(client, job, "a.zip", archive(("a.png", png())))
    result = run_import(client, job)
    assert [result[k] for k in ("resumable", "finishable", "discardable")] == [False, True, True]
    result = run_import(client, job, finish_partial=True)
    assert result["missing"] == 2
    assert [result[k] for k in ("resumable", "finishable", "discardable")] == [False, False, False]


def test_receipt_remarks_on_half_a_jpeg():
    import subprocess

    client, user = account()
    job = arrival(client, library(client, user), 1)
    whole = subprocess.run(
        ["convert", "-size", "640x480", "-seed", "7", "plasma:", "jpg:-"], capture_output=True, check=True
    ).stdout
    receive(
        client, job, "one.zip", archive(("half.jpg", whole[: len(whole) // 2]), ("whole.jpg", whole))
    )
    result = run_import(client, job)
    assert result["counts"]["imported"] == 2 and result["counts"]["incomplete"] == 1, result
    assert [i["notice"] for i in result["items"]] == ["Die Datei ist möglicherweise unvollständig.", ""]
    marked = client.get("/api/photos/imports/" + job["id"] + "?problems=true").json()["items"]
    assert [i["path"] for i in marked] == ["half.jpg"]
    # Delivered once more it is already there, and still possibly incomplete.
    again = arrival(client, job["folder_id"], 1)
    receive(client, again, "two.zip", archive(("half.jpg", whole[: len(whole) // 2])))
    result = run_import(client, again)
    assert result["counts"]["duplicate"] == 1 and result["counts"]["incomplete"] == 1, result


def test_receipt_says_nothing_about_a_healthy_photo_without_a_companion_file():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(client, job, "one.zip", archive(("b.png", png(5, 6))))
    assert [i["notice"] for i in run_import(client, job)["items"]] == [""]


def test_receipt_tells_of_a_zip_inside_and_names_the_damaged_part():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(client, job, "one.zip", archive(("more.zip", archive(("a.png", png())))))
    result = run_import(client, job)
    assert result["nested"] == 1 and result["damaged_names"] == [], result


def choose(client, job, *files):
    reply = client.post(
        "/api/photos/imports/" + job["id"] + "/files", json=[[name, len(data)] for name, data in files]
    )
    assert reply.status_code == 200, reply.text


def test_receipt_knows_what_a_later_selection_chose():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    first = archive(("a.png", png()))
    choose(client, job, ("x-001.zip", first))
    receive(client, job, "x-001.zip", first)
    run_import(client, job)
    second, third = archive(("b.png", png(5, 6))), archive(("c.png", png(7, 6)))
    choose(client, job, ("x-002.zip", second), ("x-003.zip", third))
    receive(client, job, "x-002.zip", second)
    offer(client, job, "x-003.zip", third).raise_for_status()
    result = run_import(client, job)
    assert (result["received"], result["missing"], result["parts"]) == (2, 1, 3), result
    assert result["unsent"] == ["x-003.zip"] and not result["complete"], result


def test_receipt_misses_half_a_file_that_only_looks_like_one_that_came():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    first, other = archive(("a.png", png())), archive(("b.png", png()))
    assert len(first) == len(other)
    choose(client, job, ("x.zip", first))
    receive(client, job, "x.zip", first)
    choose(client, job, ("x.zip", other))
    offer(client, job, "x.zip", other).raise_for_status()
    assert not run_import(client, job)["complete"]


def test_receipt_counts_a_zip_downloaded_twice_as_one_part():
    client, user = account()
    job = arrival(client, library(client, user), 3)
    one, two = archive(("a.png", png())), archive(("b.png", png(5, 6)))
    choose(client, job, ("x.zip", one), ("x (1).zip", one), ("y.zip", two))
    for name, data in (("x.zip", one), ("x (1).zip", one), ("y.zip", two)):
        receive(client, job, name, data)
    result = run_import(client, job)
    assert result["missing"] == 0 and result["complete"], result
    assert result["counts"]["imported"] == 2 and not result["finishable"], result


def test_receipt_accepts_the_download_done_again_under_another_name():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    broken = archive(("a.png", png()), ("b.png", png(5, 6)))
    choose(client, job, ("x.zip", broken[:-10]))
    receive(client, job, "x.zip", broken[:-10])
    choose(client, job, ("x (1).zip", broken))
    receive(client, job, "x (1).zip", broken)
    result = run_import(client, job)
    assert result["part_errors"] == [] and result["missing"] == 0 and result["complete"], result


def test_receipt_drops_a_damaged_part_only_for_the_same_file_whole():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    broken = archive(("a.png", png()), ("b.png", png(5, 6)))
    # Another batch of the same name, sent before and after, is no replacement.
    other, later = archive(("c.png", png(7, 6))), archive(("d.png", png(9, 6)), ("e.png", png(9, 8)))
    choose(client, job, ("x.zip", other), ("x.zip", broken[:-10]))
    receive(client, job, "x.zip", other)
    receive(client, job, "x.zip", broken[:-10])
    choose(client, job, ("x.zip", later))
    receive(client, job, "x.zip", later)
    result = run_import(client, job)
    assert [e["name"] for e in result["part_errors"]] == ["x.zip"] and not result["complete"], result
    choose(client, job, ("x.zip", broken))
    receive(client, job, "x.zip", broken)
    result = run_import(client, job)
    assert result["part_errors"] == [] and result["missing"] == 0 and result["complete"], result


def test_receipt_counts_what_it_does_not_take_and_packed_exports():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(client, job, "one.zip", archive(("old.3gp", b"film"), ("more.tgz", b"packed"), ("a.jfif", b"picture")))
    result = run_import(client, job)
    assert result["counts"]["not_imported"] == 3 and result["counts"]["other"] == 0, result


def test_receipt_takes_no_single_number_for_a_series():
    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(client, job, "DCIM-101.zip", archive(("a.png", png())))
    result = run_import(client, job)
    assert result["gaps"] == [] and result["complete"], result


def test_receipt_says_that_albums_of_one_title_became_one():
    from test_photo_assignment import sleeve

    client, user = account()
    job = arrival(client, library(client, user), 1)
    receive(
        client,
        job,
        "one.zip",
        archive(
            ("A/a.png", png()),
            ("A/metadata.json", sleeve("Urlaub")),
            ("B/b.png", png(5, 6)),
            ("B/metadata.json", sleeve("Urlaub")),
        ),
    )
    result = run_import(client, job)
    said = [i["notice"] for i in result["items"] if i["path"].endswith("metadata.json")]
    assert said == ["Alben mit gleichem Titel wurden zusammengelegt."] * 2, result


def test_receipt_takes_a_file_once_by_folder_and_once_by_name_and_still_misses_the_rest():
    client, user = account()
    job = arrival(client, library(client, user), 3)
    one, other = png(), png(5, 6)
    choose(client, job, ("A/a.png", one), ("a.png", one), ("b.png", other))
    opened = offer(client, job, "a.png", one, import_path="A/a.png")
    assert opened.status_code == 200, opened.text
    path = "/api/drive/uploads/" + opened.json()["id"]
    client.put(path, params={"offset": 0}, content=one).raise_for_status()
    client.post(path + "/finish").raise_for_status()
    result = run_import(client, job)
    assert (result["missing"], result["unsent"], result["complete"]) == (1, ["b.png"], False), result


def test_receipt_of_a_large_selection_stays_small_and_quick():
    from time import monotonic

    client, user = account()
    job = arrival(client, library(client, user), 1)
    # What the page sends in one request: 500 long paths.
    paths = [["Takeout/" + "x" * 140 + f"/{i}.jpg", i + 1] for i in range(500)]
    assert client.post("/api/photos/imports/" + job["id"] + "/files", json=paths).status_code == 200
    with connection() as db:
        db.execute(
            "INSERT INTO photo_import_chosen SELECT %s,'d/'||n||'.jpg',n FROM generate_series(1,100000) n",
            (job["id"],),
        )
        db.execute(
            "INSERT INTO photo_import_parts(id,import_id,name,size,sha256,stamp,processed) "
            "SELECT gen_random_uuid(),%s,'d/'||n||'.jpg',n,n::text,'[]',true FROM generate_series(1,50000) n",
            (job["id"],),
        )
        db.execute("ANALYZE photo_import_chosen")
        db.execute("ANALYZE photo_import_parts")
    start = monotonic()
    result = report(client, job)
    once = monotonic() - start
    start = monotonic()
    client.get("/api/photos/imports").raise_for_status()
    print("PHOTO_RECEIPT_SCALE report", round(once, 2), "history", round(monotonic() - start, 2))
    assert result["missing"] == result["unsent_count"] == 50500 and len(result["unsent"]) == 20
