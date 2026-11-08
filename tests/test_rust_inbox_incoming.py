"""Source attachments cross real IMAP TLS into the native encrypted draft store."""

from uuid import uuid4

from test_rust_api import auth, rust_server as rust_server
from test_rust_inbox_download import attachment
from test_rust_mail_folders import mailbox, imap_server as imap_server
from test_inbox_tasks import inbox_target as inbox_target
from server.db import connection


def prepared(request, imap_server, monkeypatch, tmp_path):
    raw = b"Original private attachment\x00" * 80
    attachment(imap_server, raw, name="Original.bin")
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    native = request.getfixturevalue("rust_server")
    source = native.get(
        "/api/inbox/accounts/" + cfg["id"] + "/messages/1", headers=auth(owner), params={"validity": 7}
    )
    source.raise_for_status()
    draft = owner.post(
        "/api/inbox/drafts",
        json={"id": str(uuid4()), "account_id": cfg["id"], "source_id": source.json()["reference_id"]},
    )
    draft.raise_for_status()
    return owner, user, cfg, source.json(), draft.json(), native, raw


def test_native_forward_part_and_retry(inbox_target, imap_server, request, monkeypatch, tmp_path):
    owner, user, cfg, source, draft, native, raw = prepared(request, imap_server, monkeypatch, tmp_path)
    path = "/api/inbox/drafts/" + draft["id"] + "/source-attachments/0"
    payload = {"source_id": source["reference_id"], "revision": 1, "operation_id": str(uuid4())}
    result = native.post(path, headers=auth(owner), json=payload)
    assert result.status_code == 200, result.text
    value = result.json()
    assert value["revision"] == 2 and value["attachments"][0]["name"] == "Original.bin"
    downloaded = owner.get(
        "/api/inbox/drafts/" + draft["id"] + "/attachments/" + value["attachments"][0]["id"]
    )
    assert downloaded.content == raw
    reads = len(imap_server["parts_read"])
    assert native.post(path, headers=auth(owner), json=payload).json() == value
    assert len(imap_server["parts_read"]) == reads
    assert (
        native.post(path, headers=auth(owner), json={**payload, "source_id": str(uuid4())}).status_code == 409
    )
    assert native.post(path.replace("/0", "/1000"), headers=auth(owner), json=payload).status_code == 404


def test_source_moved_during_download_is_not_published(
    inbox_target, imap_server, request, monkeypatch, tmp_path
):
    owner, user, cfg, source, draft, native, raw = prepared(request, imap_server, monkeypatch, tmp_path)

    def moved(_):
        with connection(user["id"]) as db:
            db.execute("UPDATE inbox_message_states SET uid=2 WHERE id=%s", (source["reference_id"],))

    imap_server["on_part"] = moved
    path = "/api/inbox/drafts/" + draft["id"] + "/source-attachments/0"
    payload = {"source_id": source["reference_id"], "revision": 1, "operation_id": str(uuid4())}
    result = native.post(path, headers=auth(owner), json=payload)
    assert result.status_code == 409, result.text
    assert owner.get("/api/inbox/drafts/" + draft["id"]).json()["attachments"] == []
