"""Source attachments cross real IMAP TLS into the native encrypted draft store."""

from uuid import uuid4
import pytest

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


@pytest.mark.parametrize("mode", ["reply", "reply_all", "forward"])
def test_native_compose_preserves_recipients_signature_and_original(
    inbox_target, imap_server, request, monkeypatch, tmp_path, mode
):
    from psycopg.types.json import Jsonb
    from test_rust_mail_body import mixed

    mixed(imap_server)
    imap_server["messages"][1] = (
        b"From: Sender <sender@example.test>\r\nReply-To: Reply <reply@example.test>\r\nTo: owner@example.test, Copy <copy@example.test>\r\nCc: Reply <reply@example.test>, copy@example.test, cc@example.test\r\nSubject: Test original\r\n\r\n"
    )
    owner, user, cfg, _ = mailbox(imap_server, monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_accounts SET preferences=%s WHERE id=%s",
            (Jsonb({"signature": "Grüsse\nLumen"}), cfg["id"]),
        )
    native = request.getfixturevalue("rust_server")
    source = native.get(
        "/api/inbox/accounts/" + cfg["id"] + "/messages/1", headers=auth(owner), params={"validity": 7}
    ).json()
    path = "/api/inbox/messages/" + source["reference_id"] + "/compose"
    response = native.get(path, headers=auth(owner), params={"mode": mode})
    assert response.status_code == 200, response.text
    value = response.json()
    expected = owner.get(path, params={"mode": mode})
    assert expected.status_code == 200, expected.text
    expected = expected.json()
    assert value.pop("id") != expected.pop("id")
    assert value == expected
    assert value["body"] == "\n\nGrüsse\nLumen"
    if mode == "reply_all":
        assert value["recipients"] == ["reply@example.test"] and value["cc"] == [
            "copy@example.test",
            "cc@example.test",
        ]
    if mode == "forward":
        assert value["source_attachments"][0]["name"] == "report.pdf" and value["forwarded"]["body"]
    assert owner.get("/api/inbox/drafts").json() == []
