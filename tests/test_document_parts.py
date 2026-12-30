"""Read, find and change an address held only in the active page style."""
import os
import subprocess
from uuid import uuid4
from zipfile import ZipFile

import pytest

import native_worker
from database import connection
from document_fixtures import archive, pdf
from file_fixtures import immutable_file
from rust_tool_fixture import drive_tools, running  # noqa: F401
from test_auth import account
from test_reader_office import documents
from test_rust_api import auth, rust_server as rust_server
from test_rust_document_jobs import queue_schema
from test_rust_document_tool import invoke
from test_text_languages import preparation, sections

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def letter():
    namespaces = ' '.join(f'xmlns:{key}="urn:oasis:names:tc:opendocument:xmlns:{key}:1.0"'
                          for key in ('office', 'text', 'style'))
    return archive({
        "mimetype": "application/vnd.oasis.opendocument.text",
        "content.xml": f"""<office:document-content {namespaces}><office:body><office:text>
            <text:p>Welcome</text:p></office:text></office:body></office:document-content>""",
        "styles.xml": f"""<office:document-styles {namespaces}><office:master-styles>
            <style:master-page style:name="Standard">
            <style:header><text:p>Lindenweg 12</text:p></style:header>
            <style:footer><text:p>Linden<text:span>weg 12</text:span></text:p></style:footer>
            </style:master-page></office:master-styles></office:document-styles>""",
    })


def test_only_the_current_address_is_read_and_found_after_replace(tmp_path):
    owner, user = account()
    task = running(owner, user)
    path = tmp_path / "Letter.odt"
    path.write_bytes(letter())

    def publish(previous=None):
        data = {"replaces": previous["id"], "expected_revision": previous["revision"]} if previous else {}
        saved = owner.post("/api/files", data=data, files={"file": (
            path.name, path.read_bytes(), "application/vnd.oasis.opendocument.text")})
        assert saved.status_code == 200, saved.text
        return saved.json()

    def check(row, address, absent):
        args = {"id": row["id"]}
        read = invoke(task, "lumen_files_read", args)
        assert read["text"].count(address) == 2 and absent not in read["text"]
        assert [b["location"]["part"] for b in read["blocks"] if address in read["text"][b["start"]:b["end"]]] == [
            "styles.xml/header", "styles.xml/footer"]
        assert native_worker.document_prepare(row["id"]) == {"prepared": True}
        assert invoke(task, "lumen_files_read", args)["text"] == read["text"]
        hits = invoke(task, "lumen_files_search", {"query": address.split()[0]})
        assert [hit["id"] for hit in hits] == [row["id"]]
        assert not invoke(task, "lumen_files_search", {"query": absent.split()[0]})

    old, new = "Lindenweg 12", "Mühlgasse 7"
    first = publish()
    check(first, old, new)
    result = subprocess.run([os.environ["LUMEN_DOCUMENT_BIN"], "replace", path, "--search", old, "--replace", new],
                            check=True, capture_output=True, text=True)
    assert "vorher=2 ersetzt=2 danach=0" in result.stdout
    with ZipFile(path) as package:
        assert all(b"Linden" not in package.read(name) for name in package.namelist())
    check(publish(first), new, old)


def test_old_readings_are_replaced_once_and_stay_available_until_then(rust_server):
    owner, user = account()
    queue_schema()
    files = documents()
    files["odt"] = letter()
    files["pdf"] = pdf("Amount 12")
    old = [immutable_file(uuid4(), user["data_owner"], user, "Old." + ext, data) for ext, data in files.items()]
    fresh = immutable_file(uuid4(), user["data_owner"], user, "New.odt", letter())
    plain = immutable_file(uuid4(), user["data_owner"], user, "Plain.txt", b"unchanged")
    for row in [*old, fresh, plain]:
        assert native_worker.document_prepare(row["id"]) == {"prepared": True}
    with connection() as db:
        for row in old:
            db.execute("UPDATE document_preparations SET resume=resume-'parts' WHERE file_id=%s", (row["id"],))
            db.execute("UPDATE document_sections SET payload=jsonb_set(payload,'{text}','\"old words\"') WHERE file_id=%s",
                       (row["id"],))
    unchanged = [preparation(f) for f in (fresh, plain)]
    assert native_worker.document_enqueue() == len(old)
    for row in old:
        assert preparation(row)["resume"]["again"] is True and sections(row) == ["old words"]
    # The search goes on with what was read before.
    found = rust_server.get("/api/drive/documents/search?query=old", headers=auth(owner)).json()
    assert {hit["id"] for hit in found} == {str(row["id"]) for row in old}
    assert native_worker.drain("document-previews") == len(old)
    for row in old:
        assert preparation(row)["state"] == "complete"
        assert "old words" not in sections(row)
        if row["name"].endswith(".odt"):
            assert sections(row)[0].count("Lindenweg 12") == 2
    assert native_worker.document_enqueue() == 0
    assert [preparation(f) for f in (fresh, plain)] == unchanged
