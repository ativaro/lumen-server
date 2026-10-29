from contextlib import nullcontext
from datetime import date
import base64
import json

import pytest
from fastapi import HTTPException
from server import mail_transport
from server.mail_search import MailSearch, criteria, search
from test_mail_listing import Mailbox


def test_search_escapes_text_and_compiles_dates_flags_without_commands():
    keys = criteria(
        'a" \\ test',
        dict(
            sender="lea@example.test",
            recipient="alex",
            after_date=date(2026, 10, 1),
            before_date=date(2026, 11, 1),
            status="unread",
            flagged=True,
        ),
    )
    assert keys == [
        "TEXT",
        b'"a\\" \\\\ test"',
        "FROM",
        b'"lea@example.test"',
        "TO",
        b'"alex"',
        "SINCE",
        "01-Oct-2026",
        "BEFORE",
        "01-Nov-2026",
        "UNSEEN",
        "FLAGGED",
    ]
    with pytest.raises(HTTPException):
        criteria("test\r\nUID STORE 1", {})


def test_all_folder_search_uses_one_session_per_bounded_page_and_carries_uid_epoch(monkeypatch):
    clients = []

    def opened(*a, **kw):
        client = Mailbox()
        client.list = lambda: ("OK", [b'() "/" "INBOX"', b'() "/" "Sent"'])
        clients.append(client)
        return nullcontext(client)

    monkeypatch.setattr(mail_transport, "mail_client", opened)
    cfg = dict(username="test", password="test")
    first = search({}, cfg, MailSearch(query="offer"))
    assert len(first["messages"]) == 30 and len(clients) == 1
    assert json.loads(base64.urlsafe_b64decode(first["next"] + "=" * (-len(first["next"]) % 4))) == [
        "INBOX",
        7,
        "7",
    ]
    second = search({}, cfg, MailSearch(query="offer", cursor=first["next"]))
    assert len(second["messages"]) == 30 and {m["folder"] for m in second["messages"]} == {"INBOX", "U2VudA"}
    third = search({}, cfg, MailSearch(query="offer", cursor=second["next"]))
    assert len(third["messages"]) == 12 and third["next"] is None
    assert sum(len(c.fetches) for c in clients) == 4
    with pytest.raises(HTTPException) as error:
        search({}, cfg, MailSearch(cursor="invalid"))
    assert error.value.status_code == 422


def test_private_search_route_registers_sources_rechecks_grants_and_rejects_invalid_filters(
    monkeypatch, tmp_path, isolated_database
):
    from test_inbox import setup
    from test_auth import account
    from test_desktop_inbox import connect

    owner, user, cfg = setup(monkeypatch, tmp_path)
    calls = []

    def run(target, config, options):
        calls.append(options)
        return dict(
            messages=[dict(uid=2, validity="1", folder="U2VudA", subject="Offer", sender="lea@example.test")],
            next=None,
            folders=[],
        )

    monkeypatch.setattr("server.mail_search.search", run)
    path = "/api/inbox/accounts/" + cfg["id"] + "/search"
    result = owner.get(path + "?sender=lea&status=unread").json()
    assert result["messages"][0]["reference_id"] and calls[0].status == "unread"
    stranger, _ = account()
    assert stranger.get(path).status_code == 404
    device, native = connect(owner, user, ["inbox"])
    assert native.get(path).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert native.get(path).status_code == 403 and len(calls) == 2
    assert owner.get(path + "?query=a%0D%0AUID").status_code == 422
    assert owner.get(path + "?after_date=2026-11-01&before_date=2026-10-01").status_code == 422
    assert owner.get(path + "?status=execute").status_code == 422
