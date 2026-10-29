"""Conversation links are private headers, never a subject heuristic."""

from uuid import uuid4
from test_inbox import setup
from test_auth import account
from test_desktop_inbox import connect
from server.db import connection
from server.inbox_messages import remember_result


def test_thread_joins_folders_and_missing_ancestors_but_not_subjects(
    monkeypatch, tmp_path, isolated_database
):
    client, user, cfg = setup(monkeypatch, tmp_path)
    rows = [
        dict(
            uid=i,
            validity="1",
            subject="Same title",
            sender="Reader <reader@example.test>",
            to=cfg["address"],
            sent="2026-10-29T10:00:00Z",
            folder="INBOX" if i % 2 else "Sent",
            message_id=f"<m{i}@example.test>",
            references=refs,
        )
        for i, refs in [
            (1, ""),
            (2, "<m1@example.test>"),
            (3, "<missing@example.test> <m2@example.test>"),
            (4, ""),
            (5, "not-an-id"),
            (6, "<alien@example.test>"),
        ]
    ]
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(db, mail, user, dict(messages=rows))
    path = "/api/inbox/messages/" + str(rows[0]["reference_id"]) + "/thread"
    r = client.get(path)
    assert r.status_code == 200, r.text
    assert {str(row["reference_id"]) for row in r.json()["items"]} == {
        str(row["reference_id"]) for row in rows[:3]
    }
    assert not r.json()["truncated"] and r.json()["coverage"] == "known_headers"
    alien, _ = account()
    assert alien.get(path).status_code == 404
    device, native = connect(client, user, ["inbox"])
    assert native.get(path).status_code == 200
    client.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert native.get(path).status_code == 403
    client.delete("/api/inbox/accounts/" + cfg["id"])
    assert client.get(path).status_code == 404


def test_thread_includes_accepted_replies_without_exposing_bcc(monkeypatch, tmp_path, isolated_database):
    client, user, cfg = setup(monkeypatch, tmp_path)
    row = dict(
        uid=1, validity="1", subject="Offer", sender="reader@example.test", message_id="<root@example.test>"
    )
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(db, mail, user, dict(messages=[row]))
    draft = client.post(
        "/api/inbox/drafts",
        json=dict(
            id=str(uuid4()),
            account_id=cfg["id"],
            recipients=["reader@example.test"],
            bcc=["secret@example.test"],
            subject="Re: Offer",
            body="Reply",
            source_id=str(row["reference_id"]),
        ),
    ).json()
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET state='accepted' WHERE id=%s", (draft["id"],))
    r = client.get("/api/inbox/messages/" + str(row["reference_id"]) + "/thread")
    assert r.status_code == 200, r.text
    assert len(r.json()["items"]) == 2 and "secret@example.test" not in r.text and "Reply" not in r.text
    assert any(item.get("draft_id") == draft["id"] for item in r.json()["items"])


def test_thread_caps_cycles_and_deduplicates_folder_copies(monkeypatch, tmp_path, isolated_database):
    client, user, cfg = setup(monkeypatch, tmp_path)
    rows = [
        dict(
            uid=i,
            validity="1",
            folder="INBOX",
            message_id=f"<item-{i}@example.test>",
            references="<root@example.test>",
            sent="not a date",
        )
        for i in range(1, 104)
    ]
    rows.append({**rows[0], "folder": "Sent"})
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(db, mail, user, dict(messages=rows))
    result = client.get("/api/inbox/messages/" + str(rows[0]["reference_id"]) + "/thread")
    assert result.status_code == 200, result.text
    assert len(result.json()["items"]) == 100 and result.json()["truncated"]
    assert any(r["reference_id"] == str(rows[0]["reference_id"]) for r in result.json()["items"])
    assert len({r["message_id"] for r in result.json()["items"]}) == 100
