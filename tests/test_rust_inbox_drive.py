"""Inbox file selection retains canonical Drive visibility and device grants."""

import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from database import connection

from test_auth import account
from test_desktop_inbox import connect
from test_inbox import setup
from test_inbox_inputs import drive_file, processing_area as processing_area
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server


def test_native_inbox_drive_browse_link_and_revocation(inbox_target, request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    folder = owner.post("/api/file-folders", json={"id": str(uuid4()), "name": "Offers"}).json()
    nested = drive_file(owner, user, inbox_target[0], folder=folder["id"])
    root = drive_file(owner, user, inbox_target[0], name="Root%.txt", data=b"root")
    device, desktop = connect(owner, user, ["inbox", "drive"])
    _, denied = connect(owner, user, ["inbox"])
    native = request.getfixturevalue("rust_server")
    for params, expected in [
        ({}, [root["id"]]),
        ({"folder": folder["id"]}, [nested["id"]]),
        ({"query": "Offerte"}, [nested["id"]]),
        ({"query": "%"}, [root["id"]]),
    ]:
        response = native.get("/api/inbox/drive", headers=auth(owner), params=params)
        assert response.status_code == 200, response.text
        assert response.json() == owner.get("/api/inbox/drive", params=params).json()
        assert [v["id"] for v in response.json()["items"]] == expected
    path = "/api/inbox/drive/" + nested["id"] + "/link"
    query = {"revision": nested["revision"]}
    assert native.get(path, headers=auth(owner), params=query).json() == owner.get(path, params=query).json()
    assert native.get(path, headers=auth(desktop), params=query).status_code == 200
    assert native.get(path, headers=auth(denied), params=query).status_code == 403
    assert native.get(path, headers=auth(owner), params={"revision": 99}).status_code == 409
    foreign, _ = account()
    assert native.get(path, headers=auth(foreign), params=query).status_code == 404
    assert native.get("/api/inbox/drive", headers=auth(foreign)).json()["items"] == []
    owner.put(
        "/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["inbox"]}
    ).raise_for_status()
    assert native.get("/api/inbox/drive", headers=auth(desktop)).status_code == 403
    assert native.get(path, headers=auth(desktop), params=query).status_code == 403


def test_native_inbox_drive_pages_ignore_trashed_and_keep_inventory(
    inbox_target, request, monkeypatch, tmp_path
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    files = [drive_file(owner, user, inbox_target[0], name=f"File {i}.txt", data=b"a") for i in range(3)]
    owner.patch(
        "/api/files/" + files[0]["id"], json={"name": files[0]["name"], "revision": 1, "trashed": True}
    ).raise_for_status()
    native = request.getfixturevalue("rust_server")
    page = native.get("/api/inbox/drive", headers=auth(owner), params={"limit": 1}).json()
    second = native.get(
        "/api/inbox/drive", headers=auth(owner), params={"limit": 1, "after": page["next"]}
    ).json()
    assert len(page["items"]) == len(second["items"]) == 1
    assert {page["items"][0]["id"], second["items"][0]["id"]} == {v["id"] for v in files[1:]}
    assert second["next"] is None and second["folders"] == []
    assert len(native.get("/api/drive/inventory", headers=auth(owner)).json()["items"]) == 3
    assert native.get("/api/inbox/drive", headers=auth(owner), params={"query": "x" * 201}).status_code == 422
    assert (
        native.get(
            "/api/inbox/drive/" + files[0]["id"] + "/link", headers=auth(owner), params={"revision": 2}
        ).status_code
        == 404
    )


def test_native_drive_attachment_preserves_bytes_provenance_and_retry(
    inbox_target, request, monkeypatch, tmp_path
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    raw = b"%PDF-1.4\nPrivate source file"
    source = drive_file(owner, user, inbox_target[0], data=raw)
    draft = owner.post("/api/inbox/drafts", json={"id": str(uuid4()), "account_id": cfg["id"]}).json()
    device, desktop = connect(owner, user, ["inbox", "drive"])
    _, denied = connect(owner, user, ["inbox"])
    native = request.getfixturevalue("rust_server")
    content = native.get("/api/files/" + source["id"] + "/content", headers=auth(owner))
    assert content.status_code == 200, content.text
    assert content.content == raw
    path = "/api/inbox/drafts/" + draft["id"] + "/drive-attachments/" + source["id"]
    body = {"operation_id": str(uuid4()), "revision": 1, "file_revision": source["revision"]}
    assert native.post(path, headers=auth(denied), json=body).status_code == 403
    assert native.post(path, headers=auth(owner), json={**body, "file_revision": 99}).status_code == 409
    result = native.post(path, headers=auth(desktop), json=body)
    assert result.status_code == 200, result.text
    value = result.json()
    item = value["attachments"][0]
    assert item["source"] == {
        "id": source["id"],
        "revision": source["revision"],
        "version": source["version"],
    }
    assert owner.get("/api/inbox/drafts/" + draft["id"] + "/attachments/" + item["id"]).content == raw
    assert native.post(path, headers=auth(owner), json=body).json() == value
    assert owner.post(path, json=body).json() == value
    assert owner.get("/api/files/" + source["id"]).json()["revision"] == source["revision"]
    owner.put(
        "/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["inbox"]}
    ).raise_for_status()
    assert native.post(path, headers=auth(desktop), json=body).status_code == 403


def test_native_drive_copy_rejects_changed_or_foreign_content(inbox_target, request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    source = drive_file(owner, user, inbox_target[0], data=b"exact")
    draft = owner.post("/api/inbox/drafts", json={"id": str(uuid4()), "account_id": cfg["id"]}).json()
    native = request.getfixturevalue("rust_server")
    path = "/api/inbox/drafts/" + draft["id"] + "/drive-attachments/" + source["id"]
    body = {"operation_id": str(uuid4()), "revision": 1, "file_revision": source["revision"]}
    foreign, other, foreign_cfg = setup(monkeypatch, tmp_path)
    alien = foreign.post(
        "/api/inbox/drafts", json={"id": str(uuid4()), "account_id": foreign_cfg["id"]}
    ).json()
    assert (
        native.post(path.replace(draft["id"], alien["id"]), headers=auth(foreign), json=body).status_code
        == 404
    )
    with connection() as db:
        db.execute("UPDATE files SET sha256=%s WHERE id=%s", ("0" * 64, source["id"]))
    result = native.post(path, headers=auth(owner), json=body)
    assert result.status_code == 409, result.text
    assert owner.get("/api/inbox/drafts/" + draft["id"]).json()["attachments"] == []


def test_a_waiting_attachment_holds_up_no_upload(inbox_target, request, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    source = drive_file(owner, user, inbox_target[0])
    drafts = [owner.post("/api/inbox/drafts", json={"id": str(uuid4()), "account_id": cfg["id"]}).json()
              for _ in range(2)]
    native = request.getfixturevalue("rust_server")
    body = {"operation_id": str(uuid4()), "revision": 1, "file_revision": source["revision"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as db:
            # Both places to copy are taken (`rust/src/access.rs`).
            for key in (86249070, 86249071):
                db.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
            waiting = [pool.submit(native.post, f"/api/inbox/drafts/{draft['id']}/drive-attachments/{source['id']}",
                                   headers=auth(owner), json=body, timeout=30) for draft in drafts]
            time.sleep(1)
            began = time.monotonic()
            uploaded = native.post("/api/files", headers=auth(owner), timeout=30,
                                   files={"file": ("New.txt", b"new", "text/plain")})
            assert uploaded.status_code == 200 and time.monotonic() - began < 3, uploaded.text
        assert [call.result(30).status_code for call in waiting] == [200, 200]
