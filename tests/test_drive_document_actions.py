"""Real Drive publication, source rights, portable references and idempotent exports."""

from uuid import uuid4

from database import connection
from file_fixtures import immutable_file
from test_auth import account
from test_compose_pdf_jobs import ready as ready_fixture
from test_desktop_app_tasks import environment as environment_fixture
from test_drive_sharing import grant, endpoint


ready=ready_fixture
environment=environment_fixture


def source(ready, name="Original.pdf", data=None):
    with connection() as db:
        db.execute(
            "INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (ready["target"],),
        )
    return immutable_file(
        uuid4(), ready["user"]["data_owner"], ready["user"], name, data or ready["raw"], "application/pdf"
    )


def test_copy_replay_changed_destination_and_read_only_source_share(ready):
    client = ready["owner"]
    file = source(ready)
    body = dict(operation_id=str(uuid4()), revision=file["revision"], name="Copy.pdf")
    path = f"/api/files/{file['id']}/copy"
    first = client.post(path, json=body)
    assert first.status_code == 200, first.text
    assert client.post(path, json=body).json()["id"] == body["operation_id"]
    assert client.get(f"/api/files/{body['operation_id']}/content").content == ready["raw"]
    assert client.post(path, json={**body, "name": "Other.pdf"}).status_code == 409
    other, person = account()
    assert (
        other.post(path, json={**body, "operation_id": str(uuid4()), "name": "Mine.pdf"}).status_code == 404
    )
    share = grant(client, file, person)
    copy = other.post(path, json={**body, "operation_id": str(uuid4()), "name": "Mine.pdf"})
    assert copy.status_code == 200, copy.text
    assert (
        client.delete(endpoint("file", file["id"]) + "/" + share["id"], params={"revision": 1}).status_code
        == 200
    )
    assert (
        other.post(path, json={**body, "operation_id": str(uuid4()), "name": "Denied.pdf"}).status_code == 404
    )
    assert other.get(f"/api/files/{copy.json()['id']}/content").content == ready["raw"]
    assert client.get(f"/api/files/{file['id']}/content").content == ready["raw"]


def test_export_replay_and_changed_request(ready):
    client = ready["owner"]
    file = source(ready)
    body = dict(
        operation_id=str(uuid4()),
        name="Ordered.pdf",
        sources=[dict(id=str(file["id"]), revision=1)],
        pages=[dict(source=0, page=2, rotation=90), dict(source=0, page=1)],
    )
    response = client.post("/api/drive/documents/export", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["report"]["pages"] == 2

    def published():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM files").fetchone()["n"]

    before = published()
    # The replay answers from the stored export: nothing is exported or published a second time.
    assert client.post("/api/drive/documents/export", json=body).json() == response.json()
    assert (
        client.post("/api/drive/documents/export", json={**body, "name": "Different.pdf"}).status_code == 409
    )
    assert published() == before
    # A source that changes while the export runs: test_native_export_source_change_during_real_ocr_withholds_result.
