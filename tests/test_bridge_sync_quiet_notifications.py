from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_auth import account
from database import connection




def test_quiet_notifications_do_not_skip_cursor(isolated_database):
    from fastapi.testclient import TestClient
    from gateway_app import app

    client, user = account()
    device = client.post("/api/devices", json={"name": "Quiet client"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    with connection() as db:
        later = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,visible_after) VALUES(%s,%s,'Quiet',now()+interval '1 hour') RETURNING id",
            (user["id"], user["data_owner"]),
        ).fetchone()["id"]
        db.execute(
            "INSERT INTO notifications(user_id,data_owner,title) VALUES(%s,%s,'Following')",
            (user["id"], user["data_owner"]),
        )
    assert native.get("/bridge/sync").json()["notifications"] == []
    with connection() as db:
        db.execute("UPDATE notifications SET visible_after=now()-interval '1 second' WHERE id=%s", (later,))
    assert [n["title"] for n in native.get("/bridge/sync").json()["notifications"]] == ["Quiet", "Following"]
