"""A derivative never grants access and never replaces a changed original."""

from rust_tool_fixture import document_invoke

from uuid import uuid4

import pytest
from fastapi import HTTPException

from database import connection
import native_worker
from file_fixtures import immutable_file
from test_auth import account
from test_rust_document_jobs import queue_schema
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke








def test_producer_reuses_durable_queue_and_stops_after_opt_out(isolated_database):
    from native_worker import apply_schema

    _, user = account()
    file = immutable_file(uuid4(), user["data_owner"], user, "Background.txt", b"Invoice in the background")
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()["found"]:
            apply_schema(db)
    native_worker.document_enqueue()
    native_worker.document_enqueue()
    with connection() as db:
        jobs = db.execute(
            "SELECT task_name,queue_name,args FROM procrastinate_jobs WHERE task_name='lumen.document.prepare'"
        ).fetchall()
        assert len(jobs) == 1 and jobs[0]["queue_name"] == "document-previews"
    # The native worker owns `lumen.document.prepare` and finishes the job it claimed.
    assert native_worker.drain("document-previews") == 1
    with connection() as db:
        assert (
            db.execute("SELECT state FROM document_preparations WHERE file_id=%s", (file["id"],)).fetchone()[
                "state"
            ]
            == "complete"
        )
        db.execute("INSERT INTO document_preferences(user_id,enabled) VALUES(%s,false)", (user["id"],))
    native_worker.document_enqueue()
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM document_preparations WHERE file_id=%s", (file["id"],)
        ).fetchone()


def test_content_search_preview_settings_and_source_changes(isolated_database):
    client, user = account()
    other, _ = account()
    file = immutable_file(
        uuid4(), user["data_owner"], user, "Neutral.txt", b"The contractor Alpine signed invoice 12345."
    )
    native_worker.document_prepare(file["id"])
    found = client.get("/api/drive/documents/search", params={"query": "Alpine"})
    assert found.status_code == 200, found.text
    rows = found.json()
    assert [row["id"] for row in rows] == [str(file["id"])]
    assert "contractor Alpine signed" in rows[0]["matches"][0]["snippet"]
    assert "offset=0" in rows[0]["matches"][0]["open_url"]
    assert other.get("/api/drive/documents/search", params={"query": "Alpine"}).json() == []
    path = f"/api/drive/documents/{file['id']}/content?revision=1"
    assert client.get(path).json()["text"].startswith("The contractor")
    assert other.get(path).status_code == 404
    assert client.get("/api/drive/documents/status").json()["states"][0]["state"] == "complete"
    assert client.put("/api/drive/documents/settings", json={"enabled": False}).status_code == 200
    assert client.get("/api/drive/documents/search", params={"query": "Alpine"}).json() == []
    assert "Alpine" in client.get(path).json()["text"]
    with connection() as db:
        assert not db.execute("SELECT 1 FROM document_sections").fetchone()
    client.put("/api/drive/documents/settings", json={"enabled": True})
    native_worker.document_prepare(file["id"])
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (file["id"],))
    assert client.get("/api/drive/documents/search", params={"query": "Alpine"}).json() == []
    assert client.get(path).status_code == 404


def test_mobile_drive_alone_can_search_read_and_preview_but_not_photos(isolated_database, drive_tools):
    import tool_dispatch as assistant_tools

    owner, user = account()
    public = immutable_file(uuid4(), user["data_owner"], user, "Readable.txt", b"ALPINE CONTRACT")
    secret = immutable_file(uuid4(), user["data_owner"], user, "Photo-private.txt", b"PHOTO SECRET")
    folder = owner.post("/api/file-folders", json={"name": "Photos"}).json()
    response = owner.put(
        "/api/photos/settings", json={"enabled": True, "folder_id": folder["id"], "auto_analysis": False}
    )
    assert response.status_code == 200, response.text
    device = owner.post("/api/devices", json={"name": "Drive-only Mobile"}).json()
    task = drive_task(owner, user, device["id"])
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], secret["id"]))
        db.execute(
            "UPDATE devices SET kind='mobile',capabilities=ARRAY['tasks','drive']::text[] WHERE id=%s",
            (device["id"],),
        )
        db.execute(
            "UPDATE sessions SET device_id=%s WHERE user_id=%s AND csrf=%s",
            (device["id"], user["id"], owner.headers["X-Lumen-CSRF"]),
        )
    names = {r["name"] for r in assistant_tools.catalogue(task)}
    assert {"lumen_files_read", "lumen_files_search", "lumen_drive_search"} <= names
    found = drive_invoke(task, "lumen_drive_search", {"query": "Readable"})
    assert [r["id"] for r in found] == [str(public["id"])]
    value = document_invoke(task, "lumen_files_read", {"id": str(public["id"])}, uuid4())
    assert value["text"] == "ALPINE CONTRACT"
    assert drive_invoke(task, "lumen_drive_search", {"query": "Photo"}) == []
    with pytest.raises(HTTPException) as denied:
        document_invoke(task, "lumen_files_read", {"id": str(secret["id"])}, uuid4())
    assert denied.value.status_code == 403
    assert owner.get(f"/api/drive/documents/{public['id']}/content?revision=1").status_code == 200
    assert owner.get(f"/api/drive/documents/{secret['id']}/content?revision=1").status_code == 403


def test_a_background_job_never_takes_the_place_left_for_people(isolated_database):
    _, user = account()
    file = immutable_file(uuid4(), user["data_owner"], user, "Busy.txt", b"One of the two places is taken")
    with connection() as held:
        held.execute("SELECT pg_advisory_xact_lock(86249067)")
        native_worker.document_prepare(file["id"])
    with connection() as db:
        assert db.execute("SELECT state FROM document_preparations").fetchone()["state"] == "queued"


def test_background_admission_pressure_retries_without_publishing_or_marking_damage(
    isolated_database, monkeypatch
):
    _, user = account()
    file = immutable_file(
        uuid4(), user["data_owner"], user, "Busy.txt", b"Retry after a temporary slot shortage"
    )
    with connection() as held:
        for key in (86249067, 86249068):
            held.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
        native_worker.document_prepare(file["id"])
    with connection() as db:
        row = db.execute("SELECT state,error_code FROM document_preparations").fetchone()
        assert row == dict(state="queued", error_code=None)
        assert not db.execute("SELECT 1 FROM document_sections").fetchone()
    native_worker.document_prepare(file["id"])
    with connection() as db:
        assert db.execute("SELECT state FROM document_preparations").fetchone()["state"] == "complete"
