"""Audio Studio round 3: a recording becomes a note in Notes and material of a project; synthetic data only."""
import re
from uuid import uuid4

import native_worker
from database import connection
from test_auth import account
from test_desktop_audio import audio as audio  # noqa: F401
from test_desktop_audio import upload
from test_rust_audio import native_data as native_data  # noqa: F401

TEXT = "[00:00] Hallo Welt\n\n[01:01] Zweiter Satz"


def record(audio, recording=None, title="Planung Küche"):
    if recording is None:
        uploaded = upload(audio)
        assert uploaded.status_code == 200, uploaded.text
        recording = uploaded.json()["id"]
    body = {"id": str(uuid4()), "title": title, "mode": "meeting", "text": TEXT, "attachments": [], "recording": recording}
    created = audio.owner.post("/api/media/records", json=body)
    assert created.status_code == 200, created.text
    return created.json()


def note(client, saved, **extra):
    return client.post("/api/media/records/" + saved["id"] + "/note",
                       json={"revision": saved["revision"], "request_id": str(uuid4()), **extra})


def stored(identity):
    with connection() as db:
        return db.execute("SELECT title,body,deleted,holds_foreign FROM documents WHERE id=%s AND kind='note'", (identity,)).fetchone()


def test_note_from_a_recording_links_back_to_it_and_its_places(audio):
    saved = record(audio)
    link = "?app=media&record=" + saved["id"]
    request = {"revision": saved["revision"], "request_id": str(uuid4()), "marks": True}
    created = audio.owner.post("/api/media/records/" + saved["id"] + "/note", json=request)
    assert created.status_code == 200, created.text
    row = stored(created.json()["id"])
    day = saved["created"][:10]
    today = f"{day[8:10]}.{day[5:7]}.{day[:4]}"
    assert row["title"] == "Planung Küche"
    # The server copied the transcript: the request names the recording, the words do not pass her eyes, so they are not hers.
    assert row["holds_foreign"] is True
    assert row["body"] == f"Aus der Aufnahme [„Planung Küche“]({link}) vom {today}\n\n[00:00]({link}&t=0) Hallo Welt\n\n[01:01]({link}&t=61) Zweiter Satz\n"
    # A retry is the same note; without marks the places disappear.
    assert audio.owner.post("/api/media/records/" + saved["id"] + "/note", json=request).json()["id"] == created.json()["id"]
    plain = note(audio.owner, saved, marks=False)
    assert stored(plain.json()["id"])["body"].endswith("\n\nHallo Welt\n\nZweiter Satz\n")
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE kind='note'").fetchone()["n"] == 2
    links = audio.owner.get("/api/media/records/" + saved["id"] + "/links").json()
    assert {row["id"] for row in links["notes"]} == {created.json()["id"], plain.json()["id"]} and links["projects"] == []
    # The Audio Studio's own app session has no Notes right; strangers and old revisions get nothing.
    assert note(audio.client, saved).status_code == 403
    assert audio.client.get("/api/media/records/" + saved["id"] + "/links").status_code == 403
    stranger, _ = account()
    assert note(stranger, saved).status_code == 404
    assert stranger.get("/api/media/records/" + saved["id"] + "/links").status_code == 404
    assert note(audio.owner, {**saved, "revision": saved["revision"] + 1}).status_code == 409


def test_a_long_text_is_saved_summarised_and_made_a_note_without_place_links(audio):
    text = "\n\n".join(f"[{minute:02}:00] " + "Wort " * 30 for minute in range(900))
    recording = upload(audio).json()["id"]
    body = {"id": str(uuid4()), "title": "Vorlesung", "mode": "meeting", "text": text, "attachments": [], "recording": recording}
    saved = audio.owner.post("/api/media/records", json=body)
    assert saved.status_code == 200, saved.text
    created = note(audio.owner, saved.json(), marks=True)
    assert created.status_code == 200, created.text
    written = stored(created.json()["id"])["body"]
    assert "Wort Wort" in written and "&t=" not in written
    # The studio's summary takes the same text.
    summary = audio.client.post("/api/media/script", json={"mode": "meeting", "text": text, "idempotency_key": str(uuid4())})
    assert summary.status_code == 200 and text in summary.json()["prompt"], summary.text


def test_note_of_an_english_person_names_the_day_the_english_way(audio):
    """The note is written in her language (`english.rs`): „vom 30.11.2026“ is „of 30 Nov 2026“, not „of 30.11.2026“."""
    saved = record(audio)
    set_language = audio.owner.put("/api/sync-preferences", json={"revision": 0, "enabled": False, "profile": {"language": "en", "appearance": "glass"}})
    assert set_language.status_code == 200, set_language.text
    created = note(audio.owner, saved, marks=True)
    assert created.status_code == 200, created.text
    link = "?app=media&record=" + saved["id"]
    day = saved["created"][:10]
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"]
    said = f"{int(day[8:10])} {months[int(day[5:7]) - 1]} {day[:4]}"
    body = stored(created.json()["id"])["body"]
    assert body.startswith(f"From the recording [“Planung Küche”]({link}) of {said}\n\n"), body
    assert not re.search(r"\d\d\.\d\d\.\d{4}", body), body


def test_note_takes_lumens_summary_as_written(audio):
    saved = record(audio)
    link = "?app=media&record=" + saved["id"]
    written = "## Beschlüsse\n\n- Fliesen bestellen [01:01]\n\n## Offene Punkte\n\n- [ ] Termin klären [00:00]"
    summary = native_worker.running_task(audio.user, kind="meeting_summary", state="completed", result=written)
    created = note(audio.owner, saved, summary=str(summary["id"]), marks=True)
    assert created.status_code == 200, created.text
    row = stored(created.json()["id"])
    assert row["title"] == "Planung Küche – Zusammenfassung" and row["holds_foreign"] is True
    assert row["body"].startswith(f"Aus der Aufnahme [„Planung Küche“]({link}) vom ")
    assert row["body"].endswith(f"\n\n## Beschlüsse\n\n- Fliesen bestellen [01:01]({link}&t=61)\n\n## Offene Punkte\n\n- [ ] Termin klären [00:00]({link}&t=0)\n")
    # Only a finished summary of this person counts.
    stranger, other = account()
    foreign = native_worker.running_task(other, kind="meeting_summary", state="completed", result=written)
    running = native_worker.running_task(audio.user, kind="meeting_summary", result=written)
    for task in (foreign, running):
        assert note(audio.owner, saved, summary=str(task["id"])).status_code == 404


def test_note_takes_a_text_of_the_audio_studio_and_no_other_task(audio):
    saved = record(audio)
    ordered = {}
    for mode in ("meeting", "radio"):
        response = audio.owner.post("/api/media/script", json={"mode": mode, "text": "[00:00] Wort.", "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        ordered[mode] = response.json()["id"]
    plain = native_worker.running_task(audio.user, state="completed", result="Antwort")["id"]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='## Zusammenfassung' WHERE id=ANY(%s)", (list(ordered.values()),))
    assert note(audio.owner, saved, summary=str(plain)).status_code == 404
    # Which button ordered the text is the page's business: the server takes either.
    assert note(audio.owner, saved, summary=ordered["radio"]).status_code == 200
    created = note(audio.owner, saved, summary=ordered["meeting"])
    assert created.status_code == 200, created.text
    assert stored(created.json()["id"])["body"].endswith("## Zusammenfassung\n")
    # Her project takes the job the way the Audio Studio of the phone pins it.
    project = audio.owner.post("/api/project-collections", json={"id": str(uuid4()), "title": "Küche"}).json()
    linked = audio.owner.post("/api/project-collections/" + project["id"] + "/links",
                              json={"revision": project["revision"], "kind": "task", "resource_id": ordered["meeting"]})
    assert linked.status_code == 200, linked.text
    refused = audio.owner.post("/api/project-collections/" + project["id"] + "/links",
                               json={"revision": linked.json()["revision"], "kind": "task", "resource_id": str(plain)})
    assert refused.status_code == 404, refused.text


def test_recording_is_project_material_only_for_those_who_may_see_both(audio):
    saved = record(audio)
    project = audio.owner.post("/api/project-collections", json={"id": str(uuid4()), "title": "Küche"}).json()
    linked = audio.owner.post("/api/project-collections/" + project["id"] + "/links",
                              json={"revision": project["revision"], "kind": "file", "resource_id": saved["recording"]})
    assert linked.status_code == 200, linked.text
    links = audio.owner.get("/api/media/records/" + saved["id"] + "/links").json()
    assert [row["id"] for row in links["projects"]] == [project["id"]]
    sources = audio.owner.get("/api/project-collections/" + project["id"] + "/question-sources").json()["items"]
    assert [(row["kind"], row["id"]) for row in sources] == [("file", saved["recording"])]
    # A stranger neither sees the project nor can put the owner's recording into a project of their own.
    stranger, _ = account()
    assert stranger.get("/api/project-collections/" + project["id"]).status_code == 404
    own = stranger.post("/api/project-collections", json={"id": str(uuid4()), "title": "Fremd"}).json()
    taken = stranger.post("/api/project-collections/" + own["id"] + "/links",
                          json={"revision": own["revision"], "kind": "file", "resource_id": saved["recording"]})
    assert taken.status_code == 404
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_collection_links WHERE project_id=%s", (own["id"],)).fetchone()["n"] == 0
    removed = audio.owner.request("DELETE", "/api/project-collections/" + project["id"] + "/links",
                                  json={"revision": linked.json()["revision"], "kind": "file", "resource_id": saved["recording"]})
    assert removed.status_code == 200, removed.text
    assert audio.owner.get("/api/media/records/" + saved["id"] + "/links").json()["projects"] == []
