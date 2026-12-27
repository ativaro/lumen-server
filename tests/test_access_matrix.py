"""Every resource stays private even from an unrelated server administrator."""

from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from test_auth import account
from test_mobile_scopes import paired_mobile


def test_private_resource_matrix_including_unrelated_admin(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SOURCE_ROOTS", '{"fixture":{"path":"' + str(tmp_path) + '","title":"Fixture"}}')
    owner, u = account()
    member, _ = account()
    admin, c = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=ANY(%s)", ([u["id"], c["id"]],))
    note = owner.post(
        "/api/documents", json=dict(title="Private marker", body="not shared")
    ).json()
    file = owner.post(
        "/api/files", files={"file": ("private.txt", b"private", "text/plain")}
    ).json()
    task = owner.post(
        "/api/tasks", json=dict(prompt="private", idempotency_key=str(uuid4()))
    ).json()
    source = owner.post("/api/sources", json=dict(root_key="fixture")).json()
    for other in (member, admin):
        for path in (
            "/documents/" + note["id"],
            "/files/" + file["id"] + "/content",
            "/files/" + file["id"] + "/content?preview=true",
            "/files/" + file["id"] + "/versions",
            "/tasks/" + task["id"],
            "/tasks/" + task["id"] + "/history",
            "/sources/" + source["id"] + "/browse",
        ):
            assert other.get("/api" + path).status_code == 404, path
        for path in ("documents", "files", "events", "conversations", "routines", "sources"):
            response = other.get("/api/" + path, params={"q":"Private"})
            assert response.status_code == 200, (path,response.text)
            assert response.json() == ({"items":[],"next":None} if path == "conversations" else []), path
        found = other.get("/api/search", params={"q": "Private"})
        assert found.status_code == 200 and [group["hits"] for group in found.json()["groups"]] == [[]] * 8, found.text
        device = other.post("/api/devices", json={"name": "Private client"}).json()
        native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
        assert native.get("/bridge/tasks/" + task["id"]).status_code == 404
        assert native.get("/bridge/artifacts/" + file["id"]).status_code == 404
        assert native.get("/bridge/sync").json()["memories"] == []


def test_disabled_account_stops_running_steps_and_offline_device(monkeypatch, tmp_path):
    from native_worker import execute
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Offline desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task = owner.post(
        "/api/tasks",
        json=dict(prompt="Revocation", idempotency_key=str(uuid4())),
    ).json()

    def respond(task, context, check, progress):
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        check()
        raise AssertionError("Execution continued after revocation")

    monkeypatch.setattr("native_worker.respond", respond)
    execute(task["id"])
    with connection() as db:
        row = db.execute("SELECT state,result,artifact_id FROM tasks WHERE id=%s", (task["id"],)).fetchone()
    assert row["state"] == "failed" and not row["artifact_id"] and not row["result"]
    assert native.get("/bridge/sync").status_code == 401
    assert owner.get("/api/tasks/" + task["id"]).status_code == 401


def test_only_the_administration_makes_a_password_link(monkeypatch, tmp_path):
    """„Link für neues Passwort“ lets its holder into an account: an administrator's browser gets one for another
    person who may sign in, nobody else does."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    admin, boss = account()
    member, person = account()
    owner, paired, phone, _ = paired_mobile()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=ANY(%s)", ([boss["id"], paired["id"]],))

    def link(client, target=person["id"], **more):
        return client.post(f"/api/people/{target}/password-link", **more)

    def made():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (person["id"],)).fetchone()["n"]

    assert link(TestClient(app), headers={"Origin": "http://testserver"}).status_code == 401
    assert link(member).status_code == 403
    # An administrator's phone is no administration, and neither is a page without her confirmation or from elsewhere.
    assert link(phone).status_code == 403
    assert link(admin, headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    assert link(admin, headers={"Origin": "http://elsewhere"}).status_code == 403
    assert made() == 0
    # Her own password she changes under „Anmeldung und Sicherheit“; an unknown account is none.
    assert link(admin, boss["id"]).status_code == 400
    assert link(admin, uuid4()).status_code == 404
    given = link(admin)
    assert given.status_code == 200 and given.json()["link"].startswith("http://testserver/#recover="), given.text
    assert given.headers["cache-control"] == "no-store" and made() == 1
    # A locked account gets none.
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (person["id"],))
    assert link(admin).status_code == 409 and made() == 1
