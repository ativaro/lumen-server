from uuid import uuid4
from database import connection
from test_auth import account
from test_inbox import setup




def test_saved_searches_are_private_typed_and_keep_opaque_page_cursors_out(monkeypatch, tmp_path):
    owner, _, cfg = setup(monkeypatch, tmp_path)
    other, _ = account()
    prefs = owner.get("/api/inbox/preferences").json()
    search = dict(
        name="Offene Angebote",
        account_id=cfg["id"],
        filters=dict(query="Angebot", sender="lea@example.test", status="unread", after_date="2026-10-01"),
    )
    saved = owner.put("/api/inbox/preferences", json={**prefs, "saved_searches": [search]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["saved_searches"][0]["filters"]["after_date"] == "2026-10-01"
    assert other.get("/api/inbox/preferences").json()["saved_searches"] == []
    assert (
        owner.put(
            "/api/inbox/preferences", json={**saved.json(), "saved_searches": [search, search]}
        ).status_code
        == 422
    )
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={**saved.json(), "saved_searches": [{**search, "filters": dict(cursor="opaque-old-page")}]},
        ).status_code
        == 422
    )
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={**saved.json(), "saved_searches": [{**search, "account_id": str(uuid4())}]},
        ).status_code
        == 404
    )
    assert owner.put("/api/inbox/preferences", json={**prefs, "saved_searches": []}).status_code == 409
