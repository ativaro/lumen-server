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
