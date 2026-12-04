"""`origin.item_id` of a notice names a thing by its UUID, or is absent. The iPhone app reads it as one
(`NoticeOrigin { id: UUID?; itemId: UUID? }`) and drops the whole page of notices otherwise. A word that names a
place in an app is `origin.item_ref`. Notices stored before that field are answered right and stay as stored."""
import json
from uuid import UUID, uuid4

from database import connection
from native_worker import running_task, tool
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_task_approvals import device


def readable_by_the_phone(origin):
    for key in ("id", "item_id"):
        if origin.get(key) is not None:
            assert isinstance(origin[key], str) and len(origin[key]) == 36 and UUID(origin[key]), origin


def stored_before(user):
    """The shapes on Prod and Staging before `item_ref`, one with a real UUID and one written now."""
    system, project, item = (str(uuid4()) for _ in range(3))
    words = ["targets", "findings", f"incident:{uuid4()}", f"metric:{uuid4()}"]
    rows = [{"kind": "infrastructure", "id": system, "item_id": word} for word in words]
    rows.append({"kind": "infrastructure", "id": system, "item_ref": "targets"})
    rows.append({"kind": "project", "id": project, "item_id": item})
    expected = [{"kind": "infrastructure", "id": system, "item_ref": word} for word in words] + rows[len(words):]
    with connection() as db:
        ids = [db.execute("INSERT INTO notifications(user_id,data_owner,title,origin) VALUES(%s,%s,%s,%s::jsonb) RETURNING id",
                          (user["id"], user["data_owner"], f"Hinweis {n}", json.dumps(origin))).fetchone()["id"]
               for n, origin in enumerate(rows)]
    return ids, rows, dict(zip(ids, expected))


def answered(items, expected):
    seen = {item["id"]: item["origin"] for item in items if item["id"] in expected}
    assert seen == expected
    for item in items:
        readable_by_the_phone(item["origin"])


def unchanged(ids, rows):
    with connection() as db:
        kept = db.execute("SELECT origin FROM notifications WHERE id=ANY(%s) ORDER BY id", (ids,)).fetchall()
    assert [row["origin"] for row in kept] == rows


def test_every_way_that_serves_an_origin_answers_stored_words_as_item_ref(rust_server):
    browser, user = account()
    ids, rows, expected = stored_before(user)
    first = ids[0]
    answered(browser.get("/api/notifications").raise_for_status().json()["items"], expected)
    answered(browser.get("/api/notifications/feed").raise_for_status().json()["items"], expected)
    assert browser.get(f"/api/notifications/{first}").raise_for_status().json()["origin"] == expected[first]
    assert browser.get(f"/api/notifications/{first}/context").raise_for_status().json()["origin"] == expected[first]
    changed = browser.post(f"/api/notifications/{first}", json={"revision": 1, "read": True}).raise_for_status().json()
    assert changed["origin"] == expected[first]
    # The paired desktop: its notices, one context and its sync.
    _, bearer = device(browser, ["desktop", "tasks", "notifications"])
    answered(rust_server.get("/bridge/notifications", headers=bearer).raise_for_status().json()["items"], expected)
    assert rust_server.get(f"/bridge/notifications/{first}/context", headers=bearer).raise_for_status().json()["origin"] == expected[first]
    answered(rust_server.get("/bridge/sync", headers=bearer).raise_for_status().json()["notifications"], expected)
    # The model's list is the same answer.
    answered(tool(running_task(user), "lumen_notifications_list", {})["items"], expected)
    unchanged(ids, rows)


def test_the_page_a_phone_asks_for_is_readable_whole(rust_server):
    _, user, mobile, _ = paired_mobile()
    ids, rows, expected = stored_before(user)
    page = mobile.get("/api/notifications?after=9223372036854775807").raise_for_status().json()
    answered(page["items"], expected)
    answered(mobile.get("/api/notifications/feed").raise_for_status().json()["items"], expected)
    assert mobile.get(f"/api/notifications/{ids[0]}").raise_for_status().json()["origin"] == expected[ids[0]]
    unchanged(ids, rows)
