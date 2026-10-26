from uuid import uuid4
from server import mail_transport
from server.db import connection
from test_auth import account
from test_inbox import setup


def test_rules_preview_future_baseline_private_and_conflict_safe(monkeypatch, tmp_path):
    owner, user, config = setup(monkeypatch, tmp_path)
    stranger, _ = account()
    calls = []

    def mailbox(*args):
        calls.append(args)
        return dict(
            messages=[
                dict(
                    uid=30,
                    validity="11",
                    folder="INBOX",
                    subject="Angebot",
                    sender="Mara",
                    sent="",
                    to="Alex",
                )
            ],
            validity="11",
            before=None,
        )

    monkeypatch.setattr(mail_transport, "inbox", mailbox)
    body = dict(
        id=str(uuid4()),
        name="Angebote merken",
        account_id=config["id"],
        field="subject",
        value="angebot",
        action="important",
        enabled=True,
    )
    preview = owner.post("/api/inbox/rules/preview", json=body)
    assert preview.status_code == 200 and preview.json()["items"][0]["subject"] == "Angebot"
    assert owner.get("/api/inbox/rules").json() == []
    created = owner.post("/api/inbox/rules", json=body)
    assert created.status_code == 200, created.text
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM inbox_rules WHERE id=%s", (body["id"],)).fetchone()
        assert row["baseline_uid"] == 30 and row["baseline_validity"] == 11
    assert stranger.get("/api/inbox/rules").json() == []
    assert stranger.post("/api/inbox/rules/preview", json=body).status_code == 404
    count = len(calls)
    changed = owner.put(
        "/api/inbox/rules/" + body["id"],
        json={
            **{k: v for k, v in created.json().items() if k not in ("last_error", "checked_at")},
            "enabled": False,
        },
    )
    assert changed.status_code == 200 and len(calls) == count
    assert (
        owner.put(
            "/api/inbox/rules/" + body["id"],
            json={
                **{k: v for k, v in created.json().items() if k not in ("last_error", "checked_at")},
                "enabled": False,
            },
        ).status_code
        == 409
    )
    assert (
        owner.delete(
            "/api/inbox/rules/" + body["id"] + "?revision=" + str(changed.json()["revision"])
        ).status_code
        == 200
    )
