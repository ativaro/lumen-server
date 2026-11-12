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
