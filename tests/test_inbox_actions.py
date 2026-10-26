from contextlib import nullcontext
import pytest
from fastapi import HTTPException
from server import mail_transport


class Mailbox:
    capabilities = (b"IMAP4rev1", b"MOVE", b"UIDPLUS")

    def __init__(self):
        self.commands = []

    def select(self, name, readonly=False):
        assert readonly is False
        return "OK", []

    def response(self, key):
        return key, [b"10" if key == "UIDVALIDITY" else b"55 1:2 101:102"]

    def uid(self, *args):
        self.commands.append(args)
        if args[0] == "search":
            return "OK", [b"1 2"]
        return "OK", []


def test_move_requires_exact_mailbox_and_preserves_uid_mapping(monkeypatch):
    client = Mailbox()
    monkeypatch.setattr(mail_transport, "mail_client", lambda *a: nullcontext(client))
    cfg = dict(username="fixture", password="synthetic")
    result = mail_transport.change({}, cfg, "INBOX", 10, [1, 2], "move", "QXJjaGl2ZQ")
    assert result == dict(folder="QXJjaGl2ZQ", validity=55, uids={1: 101, 2: 102})
    assert client.commands[-1] == ("MOVE", "1,2", b'"Archive"')
    client.commands.clear()
    with pytest.raises(HTTPException) as failure:
        mail_transport.change({}, cfg, "INBOX", 11, [1, 2], "move", "QXJjaGl2ZQ")
    assert failure.value.status_code == 409 and client.commands == []


def test_unsupported_or_missing_messages_never_move(monkeypatch):
    client = Mailbox()
    monkeypatch.setattr(mail_transport, "mail_client", lambda *a: nullcontext(client))
    cfg = dict(username="fixture", password="synthetic")
    client.capabilities = (b"IMAP4rev1",)
    with pytest.raises(HTTPException) as failure:
        mail_transport.change({}, cfg, "INBOX", 10, [1, 2], "move", "QXJjaGl2ZQ")
    assert failure.value.status_code == 409
    assert not any(command[0] == "MOVE" for command in client.commands)
    client.capabilities = (b"MOVE", b"UIDPLUS")
    with pytest.raises(HTTPException):
        mail_transport.change({}, cfg, "INBOX", 10, [1, 2, 3], "move", "QXJjaGl2ZQ")
    assert not any(command[0] == "MOVE" for command in client.commands)


def test_actions_are_private_idempotent_and_keep_original_reference(monkeypatch, tmp_path):
    from uuid import uuid4
    from server import inbox
    from server.db import connection
    from test_auth import account

    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "mail-key"))
    owner, user = account()
    stranger, _ = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(inbox, "resolve", lambda _: "192.0.2.1")
    targets = [
        owner.post(
            "/api/inbox/targets",
            json=dict(host=uuid4().hex + ".invalid", port=port, protocol=protocol, tls="ssl"),
        ).json()["id"]
        for protocol, port in (("imap", 993), ("smtp", 465))
    ]
    account_id = str(uuid4())
    assert (
        owner.post(
            "/api/inbox/accounts",
            json=dict(
                id=account_id,
                title="Test",
                address="alex@example.invalid",
                username="alex",
                password="synthetic-test",
                store_credentials=True,
                imap_target=targets[0],
                smtp_target=targets[1],
            ),
        ).status_code
        == 200
    )
    mail = dict(folder="INBOX", uid=1, validity="10", subject="Angebot", sender="Mara", sent="", to="Alex")
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *args: (
            dict(mail, body="Original")
            if args[3]
            else dict(messages=[dict(mail)], validity=mail["validity"], before=None)
        ),
    )
    message = owner.get("/api/inbox/accounts/" + account_id + "/messages").json()["messages"][0]
    calls = []

    def move(*args):
        calls.append(args)
        mail.update(folder="QXJjaGl2ZQ", uid=101, validity="55")
        return dict(folder=mail["folder"], validity=55, uids={1: 101})

    monkeypatch.setattr(mail_transport, "change", move)
    payload = dict(
        operation_id=str(uuid4()),
        messages=[dict(id=message["reference_id"], revision=message["reference_revision"])],
        action="move",
        destination="QXJjaGl2ZQ",
    )
    assert stranger.post("/api/inbox/messages/actions", json=payload).status_code == 404
    result = owner.post("/api/inbox/messages/actions", json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "accepted" and len(calls) == 1
    assert (
        owner.post("/api/inbox/messages/actions", json=payload).json()["state"] == "accepted"
        and len(calls) == 1
    )
    current = owner.get("/api/inbox/messages/" + message["reference_id"])
    assert current.status_code == 200 and current.json()["reference_id"] == message["reference_id"]
    assert current.json()["folder"] == "QXJjaGl2ZQ" and current.json()["uid"] == 101
    payload = dict(
        operation_id=str(uuid4()),
        messages=[dict(id=message["reference_id"], revision=current.json()["reference_revision"])],
        action="star",
    )

    def timeout(*args):
        calls.append(args)
        raise TimeoutError("synthetic network error")

    monkeypatch.setattr(mail_transport, "change", timeout)
    assert owner.post("/api/inbox/messages/actions", json=payload).json()["state"] == "uncertain"
    count = len(calls)
    assert (
        owner.post("/api/inbox/messages/actions", json=payload).json()["state"] == "uncertain"
        and len(calls) == count
    )
