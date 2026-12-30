"""Photos sends its files the way Drive does: a phone or the Photos window may add its own pictures that way, and
what the library holds already is said before anything goes over."""
import hashlib
from uuid import uuid4

import pytest

from database import connection
from photo_fixtures import private_owner, set_role, shared_library
from test_desktop_app_session import paired
from test_desktop_photos import photo_session
from test_mobile_drive_uploads import upload_mobile
from test_mobile_panorama import grants
from test_mobile_scopes import mobile_storage
from test_photos import configure, png
from test_project_sync import paired as bridge


def intent(data, folder, name="Lake.png", mime="image/png", **more):
    return dict(name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest(), mime=mime,
                folder=folder, numbered=True, unless_there=True, **more)


def begin(client, body, base="/api/drive/uploads/", **request):
    return client.post(base + str(uuid4()), json=body, **request)


def send(client, begun, data, base="/api/drive/uploads/", **request):
    assert begun.status_code == 200, begun.text
    path = base + begun.json()["id"]
    part = client.put(path, params={"offset": 0}, content=data, **request)
    assert part.status_code == 200, part.text
    saved = client.post(path + "/finish", **request)
    assert saved.status_code == 200, saved.text
    return saved.json()


def library(owner, user):
    return configure(owner, private_owner(user))


def transfers(user):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM drive_uploads WHERE user_id=%s AND NOT completed",
                          (user["id"],)).fetchone()["n"]


def test_the_library_is_asked_before_anything_goes_over(upload_mobile):
    owner, user, _, _ = upload_mobile
    root = library(owner, user)
    below = owner.post("/api/file-folders", json={"name": "2019", "parent_id": root}).json()["id"]
    data = png()
    first = send(owner, begin(owner, intent(data, below)), data)
    # Anywhere in the library, under any name: it is there, and no transfer is left behind.
    found = begin(owner, intent(data, root, name="Anderer Name.png"))
    assert found.json() == {"existing": {"id": first["id"], "name": "Lake.png"}}, found.text
    assert transfers(user) == 0
    # Drive asks nothing and stays as it was; nor does Photos for a folder outside the library.
    plain = intent(data, root)
    del plain["unless_there"]
    assert "id" in begin(owner, plain).json()
    assert "id" in begin(owner, intent(data, None)).json()
    # Someone else's library says nothing about hers.
    other = upload_other(data)
    assert "existing" not in other
    # What lies in the trash is not there.
    trashed = owner.patch("/api/files/" + first["id"], json={
        "name": first["name"], "folder_id": below, "revision": first["revision"], "trashed": True})
    assert trashed.status_code == 200, trashed.text
    assert "id" in begin(owner, intent(data, root)).json()


def test_a_file_photos_does_not_show_is_not_already_there(upload_mobile):
    owner, user, _, _ = upload_mobile
    root = library(owner, user)
    data = png()
    # It came to Drive without a type and was moved into the library later: there it lies, and Photos shows nothing.
    plain = intent(data, None, name="Lake.heic", mime="application/octet-stream")
    del plain["unless_there"]
    hidden = send(owner, begin(owner, plain), data)
    moved = owner.patch("/api/files/" + hidden["id"],
                        json={"name": hidden["name"], "folder_id": root, "revision": hidden["revision"]})
    assert moved.status_code == 200, moved.text
    assert owner.get("/api/photos").json()["items"] == []
    saved = send(owner, begin(owner, intent(data, root)), data)
    assert [row["id"] for row in owner.get("/api/photos").json()["items"]] == [saved["id"]]


def test_a_shared_library_is_asked_like_ones_own(upload_mobile):
    from test_auth import account
    owner, user, _, _ = upload_mobile
    other, guest = account()
    space = shared_library(owner, guest, role="editor")
    root = configure(owner, space)
    data = png()
    first = send(other, begin(other, intent(data, root)), data)
    assert begin(owner, intent(data, root)).json()["existing"]["id"] == first["id"]
    # Who may only look is refused before anything of the library is said.
    set_role(owner, space, guest, "reader")
    assert begin(other, intent(data, root)).status_code == 403


def upload_other(data):
    from test_auth import account
    owner, user = account()
    return begin(owner, intent(data, library(owner, user))).json()


def test_a_device_without_photos_learns_nothing_of_the_library(upload_mobile):
    owner, user, _, _ = upload_mobile
    root = library(owner, user)
    data = png()
    send(owner, begin(owner, intent(data, root)), data)
    desktop, _ = bridge(owner, ["drive"])
    answer = begin(desktop, intent(data, root), base="/bridge/drive/uploads/")
    assert answer.status_code == 200 and "existing" not in answer.json(), answer.text


def test_a_phone_with_photos_alone_adds_its_pictures_and_nothing_else(upload_mobile):
    owner, user, mobile, identity = upload_mobile
    root = library(owner, user)
    grants(owner, identity, ["photos"])
    data = png()
    begun = begin(mobile, intent(data, root))
    assert begun.status_code == 200, begun.text
    key = "/api/drive/uploads/" + begun.json()["id"]
    assert mobile.get(key).status_code == 200
    # Another begin sweeps up what revoked devices left: hers is not one of them.
    half = png(20, 20)
    second = begin(mobile, intent(half, root, name="Zwei.png"))
    assert second.status_code == 200, second.text
    saved = send(mobile, begun, data)
    assert saved["mime"] == "image/png"
    assert saved["id"] in [row["id"] for row in mobile.get("/api/photos").json()["items"]]
    assert begin(mobile, intent(data, root)).json()["existing"]["id"] == saved["id"]
    assert mobile.delete("/api/drive/uploads/" + second.json()["id"]).status_code == 200
    drive = owner.post("/api/file-folders", json={"name": "Akten", "parent_id": None}).json()["id"]
    for refused in [intent(data, None), intent(data, drive),
                    intent(b"text", root, name="Brief.txt", mime="text/plain"),
                    {**intent(png(8, 8), root), "replaces": saved["id"], "revision": saved["revision"]}]:
        answer = begin(mobile, refused)
        assert answer.status_code == 403, (refused, answer.text)
    # Her other rights are what they were.
    assert mobile.get("/api/drive/browse").status_code == 403
    grants(owner, identity, ["notes"])
    assert begin(mobile, intent(png(9, 9), root)).status_code == 403


def test_a_phone_with_chat_and_photos_still_attaches_to_a_message(upload_mobile):
    owner, user, mobile, identity = upload_mobile
    root = library(owner, user)
    grants(owner, identity, ["chat", "photos"])
    data = png()
    picture = send(mobile, begin(mobile, intent(data, root)), data)
    assert picture["folder_id"] == root
    body = intent(b"anhang", None, name="anhang.txt", mime="text/plain")
    del body["unless_there"]
    assert send(mobile, begin(mobile, body), b"anhang")["folder_id"] is None


def test_the_photos_window_of_a_desktop_sends_the_same_way(rust_server, monkeypatch):
    monkeypatch.setenv("LUMEN_ORIGIN", rust_server.rust_env["LUMEN_ORIGIN"])
    owner, user, device, _ = paired()
    root = library(owner, user)
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=%s WHERE id=%s", (["photos"], device["id"]))
    headers = photo_session(rust_server, device, user)
    data = png()
    begun = begin(rust_server, intent(data, root), headers=headers)
    saved = send(rust_server, begun, data, headers=headers)
    again = begin(rust_server, intent(data, root), headers=headers)
    assert again.json()["existing"]["id"] == saved["id"], again.text
    waiting = begin(rust_server, intent(png(7, 7), root, name="Drei.png"), headers=headers)
    assert waiting.status_code == 200, waiting.text
    gone = rust_server.delete("/api/drive/uploads/" + waiting.json()["id"], headers=headers)
    assert gone.status_code == 200, gone.text
    assert begin(rust_server, intent(data, None), headers=headers).status_code == 403


def test_photo_library_settings_say_who_may_add(upload_mobile):
    owner, user, mobile, identity = upload_mobile
    root = library(owner, user)
    grants(owner, identity, ["photos"])
    row = mobile.get("/api/photos/settings").json()["libraries"][0]
    assert (row["folder_id"], row["can_write"], row["personal"], row["folder_name"]) == (root, True, True, "Photos")
