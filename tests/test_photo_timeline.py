from photo_fixtures import private_owner
from datetime import datetime, timezone
from test_auth import account
from test_photos import upload
from server.db import connection
from server import photo_timeline
from server.task_execution import execute
from uuid import uuid4


def dated(client, user, name, value):
    file = upload(client, private_owner(user), name)
    task = client.post("/api/photos/" + file["id"] + "/process", json={"request_id": str(uuid4())}).json()
    execute(task["id"])
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE photos SET metadata=jsonb_set(metadata,'{captured_local}',to_jsonb(%s::text)) WHERE file_id=%s",
            (value, file["id"]),
        )
    return file


def test_calendar_dates_unknowns_and_timezone_boundary(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, person = account()
    a = dated(owner, user, "New Year.png", "2020:01:01 23:20:00")
    b = dated(owner, user, "December.png", "2021:12:31 23:20:00")
    invalid = dated(owner, user, "Invalid.png", "2020:02:31 10:00:00")
    special = [dated(owner,user,"Special-"+str(i)+".png",value) for i,value in enumerate(("today","-infinity"))]
    secret = dated(other, person, "Secret.png", "2020:01:01 23:20:00")

    class Clock:
        @staticmethod
        def now(zone):
            return datetime(2026, 1, 1, 0, 30, tzinfo=timezone.utc).astimezone(zone)

    monkeypatch.setattr(photo_timeline, "datetime", Clock)
    params = {}
    zurich = owner.get("/api/photos/timeline", params={**params, "timezone": "Europe/Zurich"})
    assert zurich.status_code == 200, zurich.text
    z = zurich.json()
    assert z["today"] == "2026-01-01" and z["memory"]["cover_id"] == a["id"] and z["memory"]["count"] == 1
    assert z["undated"] == 3 and {y["year"] for y in z["years"]} == {2020, 2021}
    west = owner.get("/api/photos/timeline", params={**params, "timezone": "America/Los_Angeles"}).json()
    assert west["today"] == "2025-12-31" and west["memory"]["cover_id"] == b["id"]
    assert owner.get("/api/photos/timeline", params={**params, "timezone": "../invalid"}).status_code == 422
    assert other.get("/api/photos/timeline").json()['years'][0]['count'] == 1
    assert other.get('/api/photos',params={'year':2020}).json()['items'][0]['id'] == secret['id']
    for selection, expected in [
        ({"year": 2020}, a),
        ({"undated": True}, invalid),
        ({"anniversary": "2026-01-01"}, a),
    ]:
        rows = owner.get("/api/photos", params={**params, **selection}).json()["items"]
        expected_ids = {expected["id"]} | ({p["id"] for p in special} if selection.get("undated") else set())
        assert {r["id"] for r in rows} == expected_ids
