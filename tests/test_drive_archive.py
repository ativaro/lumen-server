"""A folder or a selection of Drive as one ZIP, written by the native server while it is sent."""
import io
import os
import zipfile
from uuid import uuid4

import httpx
import pytest

from database import DataOwner, connection
from file_fixtures import immutable_file
from test_auth import account

ZIP = "/api/files-zip"


def folder(client, name, parent=None):
    response = client.post("/api/file-folders", json={"name": name, "parent_id": parent})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def make(user, name, content, inside=None):
    file = immutable_file(uuid4(), DataOwner(user["id"]), user, "file.txt", content, mime="text/plain")
    with connection() as db:
        db.execute("UPDATE files SET name=%s,folder_id=%s WHERE id=%s", (name, inside, file["id"]))
    return str(file["id"])


def unzip(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    return {entry.filename: archive.read(entry) for entry in archive.infolist()}


@pytest.fixture
def owner(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    return account()


def test_folder_arrives_with_its_structure_umlauts_and_every_file_of_the_same_name(owner, tmp_path):
    client, user = owner
    top = folder(client, "Ärger und Glück")
    cafe = folder(client, "Café", top)
    folder(client, "Leer", top)
    elsewhere = folder(client, "Anderswo")
    large = os.urandom(400 * 1024)
    # Equal for the computer that unpacks, different for Drive.
    make(user, "Notiz.txt", b"one", top)
    make(user, "NOTIZ.txt", b"two", top)
    make(user, "notiz.TXT", b"three", top)
    make(user, "Café", b"a file named like a folder", top)
    make(user, "../a/b:c?.txt", b"no way out", top)
    # Names Windows keeps for its devices, whatever their ending; a name that only starts like one stays.
    make(user, "aux.c", b"source", top)
    make(user, "Lpt9", b"port", top)
    make(user, "Console.txt", b"console", top)
    make(user, "Ablage.txt", b"kept", folder(client, "CON", top))
    make(user, "Grüße.txt", b"Gruss", cafe)
    make(user, "groß.bin", large, cafe)
    make(user, "Fremd.txt", b"other folder", elsewhere)
    trashed = make(user, "Weg.txt", b"gone", top)
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (trashed,))

    response = client.get(ZIP, params={"folder": top})
    assert "content-length" not in response.headers
    assert response.headers["content-disposition"].endswith("%C3%84rger%20und%20Gl%C3%BCck.zip")
    found = unzip(response)

    root = "Ärger und Glück/"
    same = {name: content for name, content in found.items() if name.lower().startswith(root.lower() + "notiz")}
    assert sorted(name.lower().removeprefix(root.lower()) for name in same) == [
        "notiz (2).txt", "notiz (3).txt", "notiz.txt"]
    assert sorted(same.values()) == [b"one", b"three", b"two"]
    assert found[root + "Café/Grüße.txt"] == b"Gruss" and found[root + "Café/groß.bin"] == large
    assert found[root + "Leer/"] == b""
    # The folder keeps its name; the file of the same name gets the number.
    assert found[root + "Café (2)"] == b"a file named like a folder"
    assert found[root + ".._a_b_c_.txt"] == b"no way out"
    assert set(found) == {root, root + "Café/", root + "Leer/", *same, root + "Café/Grüße.txt",
                          root + "Café/groß.bin", root + "Café (2)", root + ".._a_b_c_.txt",
                          root + "_aux.c", root + "_Lpt9", root + "Console.txt", root + "_CON/",
                          root + "_CON/Ablage.txt"}


def test_selection_is_flat_and_every_file_needs_the_right_to_it(owner):
    client, user = owner
    stranger, other = account()
    first = make(user, "Plan.pdf", b"first", folder(client, "A"))
    second = make(user, "Plan.pdf", b"second", folder(client, "B"))
    foreign = make(other, "Geheim.txt", b"not yours")

    found = unzip(client.get(ZIP, params=[("file", first), ("file", second), ("file", first)]))
    assert sorted(found) == ["Plan (2).pdf", "Plan.pdf"] and sorted(found.values()) == [b"first", b"second"]

    for ids in ([first, foreign], [first, str(uuid4())]):
        refused = client.get(ZIP, params=[("file", value) for value in ids])
        assert refused.status_code == 404, refused.text
    assert stranger.get(ZIP, params={"file": first}).status_code == 404
    assert client.get(ZIP).status_code == 422
    assert client.get(ZIP, params={"file": "x"}).status_code == 422
    client.cookies.clear()
    assert client.get(ZIP, params={"file": first}).status_code == 401


def test_a_chosen_file_that_changed_meanwhile_still_comes_as_its_single_download(owner):
    client, user = owner
    top = folder(client, "A")
    old = make(user, "Stand.txt", b"as chosen", top)
    binned = make(user, "Weg.txt", b"binned meanwhile", top)
    newer = client.post("/api/files", data={"replaces": old}, files={"file": ("Stand.txt", b"changed", "text/plain")})
    assert newer.status_code == 200, newer.text
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (binned,))

    for chosen, content in ((old, b"as chosen"), (binned, b"binned meanwhile")):
        assert client.get(f"/api/files/{chosen}/content").content == content
    found = unzip(client.get(ZIP, params=[("file", old), ("file", binned)]))
    assert found == {"Stand.txt": b"as chosen", "Weg.txt": b"binned meanwhile"}
    # A folder holds what Drive shows in it.
    assert unzip(client.get(ZIP, params={"folder": top})) == {"A/": b"", "A/Stand.txt": b"changed"}


def test_a_shared_folder_gives_exactly_what_the_share_shows(owner):
    client, user = owner
    reader, recipient = account()
    private = folder(client, "Privat")
    shared = folder(client, "Geteilt", private)
    child = folder(client, "Kind", shared)
    make(user, "Innen.txt", b"inside", child)
    make(user, "Aussen.txt", b"outside", private)
    row = next(f for f in client.get("/api/drive/inventory").json()["folders"] if f["id"] == shared)
    grant = client.post("/api/drive/shares/folder/" + shared,
                        json={"email": recipient["email"], "revision": row["revision"], "role": "reader"})
    assert grant.status_code == 200, grant.text

    found = unzip(reader.get(ZIP, params={"folder": shared}))
    assert found["Geteilt/Kind/Innen.txt"] == b"inside" and set(found) == {
        "Geteilt/", "Geteilt/Kind/", "Geteilt/Kind/Innen.txt"}
    assert reader.get(ZIP, params={"folder": private}).status_code == 404
    revoked = client.delete(f"/api/drive/shares/folder/{shared}/{grant.json()['id']}", params={"revision": 1})
    assert revoked.status_code == 200, revoked.text
    assert reader.get(ZIP, params={"folder": shared}).status_code == 404


def test_a_file_that_cannot_be_read_breaks_the_transfer(owner, tmp_path):
    client, user = owner
    top = folder(client, "Kaputt")
    first = make(user, "a.bin", os.urandom(300 * 1024), top)
    second = make(user, "b.txt", b"second", top)

    (tmp_path / "files" / second).unlink()
    # Never a finished-looking archive with a file short or missing: the connection ends without its last chunk.
    with pytest.raises(httpx.RemoteProtocolError):
        client.get(ZIP, params={"folder": top})

    # When not even the first file opens, the answer says so before anything is sent.
    (tmp_path / "files" / first).unlink()
    refused = client.get(ZIP, params={"folder": top})
    assert refused.status_code >= 400 and refused.json()["detail"], refused.text
