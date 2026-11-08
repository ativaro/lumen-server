"""Private proactive state; native delivery is covered by test_rust_mobile_push."""

from datetime import datetime, timezone
from test_auth import account
from server.db import connection
from server.findings import parse
from server.notifications import proactive

PREFERENCES = "/api/notifications/preferences"


def notice(user, after=None):
    with connection(user["id"]) as db:
        return proactive(
            db,
            {"id": None, "actor_id": user["id"], "data_owner": user["data_owner"], "title": "Check"},
            parse(
                '{"summary":"Report","findings":[{"key":"deadline","title":"Private title","detail":"Private detail"}]}'
            ),
            after or datetime.now(timezone.utc),
        )


def test_proactive_inbox_is_private_and_push_is_an_explicit_revisioned_optin(isolated_database):
    owner, user = account()
    other, _ = account()
    assert owner.get(PREFERENCES).json() == {"proactive_push": False, "revision": 0}
    identity = notice(user)
    row = owner.get("/api/notifications").json()["items"][0]
    assert (row["id"], row["title"], row["body"], row["proactive"], row["attention"]) == (
        identity,
        "Private title",
        "Private title\nPrivate detail",
        True,
        True,
    )
    assert "push_pending" not in row and other.get("/api/notifications").json()["items"] == []
    assert (
        other.post("/api/notifications/" + str(identity), json={"revision": 1, "read": True}).status_code
        == 404
    )
    assert owner.put(PREFERENCES, json={"revision": 0, "proactive_push": "true"}).status_code == 422
    assert (
        owner.put(
            PREFERENCES, json={"revision": 0, "proactive_push": True}, headers={"X-Lumen-CSRF": "wrong"}
        ).status_code
        == 403
    )
    assert owner.put(PREFERENCES, json={"revision": 0, "proactive_push": True}).json() == {
        "revision": 1,
        "proactive_push": True,
    }
    assert owner.put(PREFERENCES, json={"revision": 0, "proactive_push": False}).status_code == 409
    queued = notice(user)
    with connection(user["id"]) as db:
        assert not db.execute("SELECT push_pending FROM notifications WHERE id=%s", (identity,)).fetchone()[
            "push_pending"
        ]
        assert db.execute("SELECT push_pending FROM notifications WHERE id=%s", (queued,)).fetchone()[
            "push_pending"
        ]
    assert owner.put(PREFERENCES, json={"revision": 1, "proactive_push": False}).status_code == 200
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM notifications WHERE push_pending").fetchone()
    assert other.get(PREFERENCES).json()["proactive_push"] is False
