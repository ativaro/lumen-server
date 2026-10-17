from uuid import uuid4
import pytest
from test_auth import account
from test_code_library import make
from server.db import connection

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture(autouse=True)
def storage(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")


def example():
    return dict(
        id=uuid4().hex,
        name="42 verdoppeln",
        expect="84",
        fields=[dict(id="amount", name="", type="number", index=0, value="42", checked=False, selected=None)],
    )


def test_history_is_private_bounded_external_and_restores_only_to_draft():
    a, user = account()
    b, _ = account()
    entry = make(a, "app", definition={"html": "<p>Original</p>"})
    url = "/api/code-library/" + entry["id"]
    for i in range(12):
        body = {k: entry[k] for k in ("kind", "title", "description", "definition", "project_id", "revision")}
        body["definition"] = {"html": f"<p>Fassung {i}</p>"}
        response = a.put(url, json=body)
        assert response.status_code == 200, response.text
        entry = response.json()
    versions = a.get(url + "/app-versions").json()
    assert [v["revision"] for v in versions] == list(range(12, 2, -1))
    value = a.get(url + "/app-versions/12").json()
    assert value["html"] == "<p>Fassung 10</p>"
    assert a.get(url).json()["definition"]["html"] == "<p>Fassung 11</p>"
    draft = a.get(url + "/app-draft").json()
    draft["value"] = value
    assert a.put(url + "/app-draft", json=draft).status_code == 200
    assert a.get(url).json()["definition"]["html"] == "<p>Fassung 11</p>"
    assert b.get(url + "/app-versions").status_code == 404
    assert b.get(url + "/app-versions/12").status_code == 404
    assert a.get(url + "/app-versions/1").status_code == 404
    with connection(user["id"]) as db:
        rows = db.execute("SELECT * FROM code_app_assets WHERE entry_id=%s", (entry["id"],)).fetchall()
        assert len(rows) == 10 and all(r["storage_target"] == "local-data" for r in rows)
        assert all("Original" not in str(r) and "Fassung" not in str(r) for r in rows)
    with connection() as db:
        assert len(db.execute("SELECT * FROM storage_gc").fetchall()) == 2


def test_examples_are_private_revision_checked_and_reject_secrets():
    a, _ = account()
    b, _ = account()
    entry = make(a, "app")
    url = "/api/code-library/" + entry["id"] + "/app-tests"
    c = example()
    response = a.put(url, json={"revision": 0, "cases": [c]})
    assert response.status_code == 200, response.text
    assert a.get(url).json() == {"revision": 1, "cases": [c]}
    assert b.get(url).status_code == 404
    assert b.put(url, json={"revision": 0, "cases": [c]}).status_code == 404
    assert a.put(url, json={"revision": 0, "cases": []}).status_code == 409
    for change in (
        {"type": "password"},
        {"type": "hidden"},
        {"type": "file"},
        {"index": True},
        {"value": "x" * 2001},
    ):
        invalid = {**c, "fields": [{**c["fields"][0], **change}]}
        assert a.put(url, json={"revision": 1, "cases": [invalid]}).status_code == 422
    assert a.put(url, json={"revision": 1, "cases": [c, c]}).status_code == 422
    assert a.put(url, json={"revision": 1, "cases": []}).json() == {"revision": 2, "cases": []}


def test_missing_storage_preserves_saved_app_and_draft():
    a, _ = account()
    entry = make(a, "app", definition={"html": "<p>Saved</p>"})
    url = "/api/code-library/" + entry["id"]
    draft = a.get(url + "/app-draft").json()
    draft["value"]["html"] = "<p>Draft</p>"
    draft = a.put(url + "/app-draft", json=draft).json()
    with connection() as db:
        db.execute("DELETE FROM storage_classes WHERE name='app_data'")
    response = a.post(url + "/app-commit", json={"revision": 1, "draft_revision": draft["revision"]})
    assert response.status_code == 409, response.text
    assert a.get(url).json()["definition"]["html"] == "<p>Saved</p>"
    assert a.get(url + "/app-draft").json() == draft
    assert a.get(url + "/app-versions").json() == []
    assert a.put(url + "/app-tests", json={"revision": 0, "cases": [example()]}).status_code == 409


def test_explicit_app_sources_recheck_current_permissions_and_revision():
    a, _ = account()
    b, _ = account()
    entry = make(a, "app")
    url = "/api/code-library/" + entry["id"] + "/app-source"
    note = a.post(
        "/api/documents", json={"title": "Quelle", "body": "Nur ausgewählter Text", "ai_allowed": True}
    ).json()
    ref = {"kind": "note", "id": note["id"], "revision": note["revision"]}
    response = a.post(url, json=ref)
    assert response.status_code == 200, response.text
    assert response.json() == {"title": "Quelle", "text": "Nur ausgewählter Text"}
    assert b.post(url, json=ref).status_code == 404
    assert a.post(url, json={**ref, "revision": 2}).status_code == 409
    foreign = b.post(
        "/api/documents", json={"title": "Privat", "body": "Foreign secret", "ai_allowed": True}
    ).json()
    assert a.post(url, json={**ref, "id": foreign["id"]}).status_code == 404
    with connection() as db:
        db.execute("UPDATE documents SET ai_override=false WHERE id=%s", (note["id"],))
    assert a.post(url, json=ref).status_code == 403


def test_retry_after_database_rollback_reuses_the_verified_object():
    from server.code_app_assets import write

    a, user = account()
    entry = make(a, "app")
    value = [example()]
    with pytest.raises(RuntimeError):
        with connection(user["id"]) as db:
            write(db, entry, "tests", 1, value, user)
            raise RuntimeError("Synthetic failure before commit")
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM code_app_assets").fetchone()["n"] == 0
    with connection(user["id"]) as db:
        write(db, entry, "tests", 1, value, user)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1
    assert a.get("/api/code-library/" + entry["id"] + "/app-tests").json()["cases"] == value


def test_drive_pdf_can_be_copied_but_a_changed_version_cannot():
    import io
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject

    a, _ = account()
    entry = make(a, "app")
    url = "/api/code-library/" + entry["id"] + "/app-source"
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 30 150 Td (Invoice 42) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    response = a.post("/api/files", files={"file": ("invoice.pdf", output.getvalue(), "application/pdf")})
    assert response.status_code == 200, response.text
    f = response.json()
    ref = dict(kind="file", id=f["id"], revision=f["version"])
    response = a.post(url, json=ref)
    assert response.status_code == 200, response.text
    assert "Invoice 42" in response.json()["text"]
    with connection() as db:
        db.execute("UPDATE files SET version=version+1 WHERE id=%s", (f["id"],))
    assert a.post(url, json=ref).status_code == 409
    assert a.post(url, json={**ref, "url": "https://invalid.example/"}).status_code == 422
