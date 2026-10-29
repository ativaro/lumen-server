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


def test_folders_and_first_page_share_one_imap_session(monkeypatch):
    client = Mailbox()
    client.list = lambda: ("OK", [b'() "/" "INBOX"', b'() "/" "Sent"'])
    opens = []

    def opened(*args, **kwargs):
        opens.append(True)
        return nullcontext(client)

    monkeypatch.setattr(mail_transport, "mail_client", opened)
    result = mail_transport.inbox({}, {"username": "test", "password": "test"}, include_folders=True)
    assert len(opens) == 1 and len(client.fetches) == 1
    assert {folder["name"] for folder in result["folders"]} == {"INBOX", "Sent"}
    assert len(result["messages"]) == 30


def test_combined_listing_rechecks_private_account_and_app_grants(monkeypatch, tmp_path, isolated_database):
    from test_inbox import setup
    from test_auth import account
    from test_desktop_inbox import connect

    owner, user, cfg = setup(monkeypatch, tmp_path)
    seen = []

    def transport(*args, **kwargs):
        seen.append(kwargs)
        return dict(folders=[dict(id="INBOX", name="Inbox")], messages=[], validity="1", before=None)

    monkeypatch.setattr(mail_transport, "inbox", transport)
    path = "/api/inbox/accounts/" + cfg["id"] + "/messages?include_folders=true"
    assert owner.get(path).json()["folders"][0]["id"] == "INBOX"
    assert seen == [{"include_folders": True}]
    foreign, _ = account()
    assert foreign.get(path).status_code == 404 and len(seen) == 1
    device, native = connect(owner, user, ["inbox"])
    assert native.get(path).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert native.get(path).status_code == 403 and len(seen) == 2


def test_sync_inventory_is_metadata_only_and_uses_the_same_bounded_header_fetch(monkeypatch):
    client=Mailbox()
    monkeypatch.setattr(mail_transport,'mail_client',lambda *a,**kw:nullcontext(client))
    result=mail_transport.inbox({}, {'username':'test','password':'test'},inventory=True)
    assert result['inventory_uids']==[str(i) for i in range(1,37)]
    assert len(result['messages'])==30 and len(client.fetches)==1


def test_background_batch_can_read_more_headers_without_changing_ui_page_size(monkeypatch):
    client=Mailbox()
    monkeypatch.setattr(mail_transport,'mail_client',lambda *a,**kw:nullcontext(client))
    result=mail_transport.inbox({}, {'username':'test','password':'test'},inventory=True,batch_size=200)
    assert len(result['messages'])==36 and result['before'] is None
    with pytest.raises(ValueError):
        mail_transport.inbox({}, {'username':'test','password':'test'},batch_size=201)
