from contextlib import nullcontext

import pytest

from server import mail_transport


class Mailbox:
    def __init__(self, unexpected=False):
        self.fetches = []
        self.unexpected = unexpected

    def select(self, *args, **kwargs):
        return "OK", []

    def response(self, name):
        return name, [b"7"]

    def uid(self, command, *args):
        if command == "search":
            return "OK", [b" ".join(str(i).encode() for i in range(1, 37))]
        assert command == "fetch"
        self.fetches.append(args[0])
        values = []
        for identity in reversed([int(v) for v in args[0].split(",")]):
            header = f"Subject: Message {identity}\r\nFrom: sender@example.test\r\n\r\n".encode()
            # UID after the literal, response order different from requested order.
            values.extend([(b"1 (FLAGS (\\Seen) BODY[HEADER.FIELDS (SUBJECT FROM)] {" + str(len(header)).encode() + b"}", header), f" UID {999 if self.unexpected else identity})".encode()])
        return "OK", values


def test_one_bounded_fetch_preserves_requested_order(monkeypatch):
    client = Mailbox()
    monkeypatch.setattr(mail_transport, "mail_client", lambda *a, **kw: nullcontext(client))
    result = mail_transport.inbox({}, {"username": "test", "password": "test"})
    assert len(client.fetches) == 1
    assert len(client.fetches[0].split(",")) == 30
    assert [m["uid"] for m in result["messages"]] == list(range(36, 6, -1))
    assert all(not m["unread"] and m["validity"] == "7" for m in result["messages"])
    assert result["before"] == 7


def test_unrequested_uid_is_rejected(monkeypatch):
    client = Mailbox(unexpected=True)
    monkeypatch.setattr(mail_transport, "mail_client", lambda *a, **kw: nullcontext(client))
    with pytest.raises(ValueError, match="Mismatched"):
        mail_transport.inbox({}, {"username": "test", "password": "test"})
