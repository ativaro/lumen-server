"""Real browser sessions and the Rust API against a disposable database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from threading import Barrier
from uuid import uuid4

import pytest

from accounts import new_session
from database import connection
from test_rust_auth import browser, ORIGIN, PHRASE
from test_mobile_scopes import paired_mobile


@pytest.fixture
def server(isolated_database, rust_server):
    return rust_server


def person(server, admin=False, active=True):
    uid = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO users(id,name,email,password_hash,admin,active) VALUES(%s,'Alex',%s,'-',%s,%s)",
                   (uid, uid + '@example.invalid', admin, active))
        return uid, browser(server, *new_session(db, uid))


def change(server, actor, target, role="admin", version=0):
    return server.post(f"/api/people/{target}/role", headers=actor, json=dict(role=role, version=version))


def history(server, actor, suffix=""):
    result = server.get("/api/people/history" + suffix, headers=actor)
    assert result.status_code == 200
    return result.json()


def test_change_checks_browser_rights_and_current_version(server):
    a, admin = person(server, True)
    b, member = person(server)
    inactive, blocked = person(server, True, False)
    for caller, code in [(ORIGIN, 401), (blocked, 401), (member, 403)]:
        assert change(server, caller, b).status_code == code
        assert server.get("/api/people/history", headers=caller).status_code == code
    for field in ["X-Lumen-CSRF", "Origin"]:
        assert change(server, {**admin, field: "wrong"}, b).status_code == 403
    assert change(server, admin, a, "member").status_code == 400
    assert server.post(f"/api/people/{a}/disable", headers=admin).status_code == 400
    assert change(server, admin, inactive, "member").status_code == 409
    assert change(server, admin, b, "guest").status_code == 422
    assert change(server, admin, b, "member").status_code == 409
    assert server.post(f"/api/people/{b}/role", headers=admin, json={"role": "admin"}).status_code == 422
    assert history(server, admin)["items"] == []
    assert change(server, admin, b).status_code == 200
    assert change(server, admin, b).status_code == 409
    assert change(server, admin, b, "member").status_code == 409
    assert server.post(f"/api/people/{b}/disable", headers=admin, json={"version": 0}).status_code == 409
    assert server.get("/api/me", headers=member).json()["user"]["admin"]
    rows = {p["id"]: p for p in server.get("/api/people", headers=admin).json()}
    assert rows[a]["actions"] == [] and rows[inactive]["actions"] == ["enable"]
    assert set(rows[b]["actions"]) == {"role", "disable", "password"} and rows[b]["version"] > 0
    assert change(server, admin, b, "member", rows[b]["version"]).status_code == 200
    assert not server.get("/api/me", headers=member).json()["user"]["admin"]
    assert server.get("/api/people/history", headers=member).status_code == 403
    assert server.post(f"/api/people/{a}/disable", headers=member).status_code == 403
    events = history(server, admin)["items"]
    assert [(e["actor_id"], e["target_id"], e["old_admin"], e["new_admin"]) for e in events] == [
        (a, b, True, False), (a, b, False, True)]
    assert events[0]["id"] > events[1]["id"] == rows[b]["version"]
    assert all(datetime.fromisoformat(e["created"]).tzinfo for e in events)


def test_a_locked_person_is_let_in_again_without_her_old_sessions_and_devices(server):
    a, admin = person(server, True)
    b, locked = person(server, True)
    token = server.post("/api/devices", headers=locked, json={"name": "Rechner"}).json()["token"]

    def from_device():
        return server.post("/bridge/notifications/reminders", headers={"Authorization": "Bearer " + token}, json={
            "title": "Erinnern", "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "idempotency_key": str(uuid4())}).status_code

    def enable(actor=admin, **body):
        return server.post(f"/api/people/{b}/enable", headers=actor, json=body).status_code

    assert from_device() == 200
    with connection() as db:
        # Her own kept code stays; a link for a new password that was open when she was locked does not come back.
        db.execute("INSERT INTO recovery_codes(user_id,code_hash,expires) VALUES(%s,'kept',NULL),(%s,'link',now()+interval '1 hour')", (b, b))
    assert enable(version=0) == 409
    assert server.post(f"/api/people/{b}/disable", headers=admin).status_code == 200
    rows = {p["id"]: p for p in server.get("/api/people", headers=admin).json()}
    version = rows[b]["version"]
    assert rows[b]["actions"] == ["enable"] and not rows[b]["active"]
    assert enable(locked, version=version) == 401
    assert enable(person(server)[1], version=version) == 403
    assert enable({**admin, "X-Lumen-CSRF": "wrong"}, version=version) == 403
    assert enable(version=version - 1) == 409
    assert enable() == 422
    assert enable(version=version) == 200
    assert enable(version=version) == 409
    assert server.get("/api/me", headers=locked).status_code == 401
    assert from_device() == 401
    with connection() as db:
        assert [row["code_hash"] for row in db.execute("SELECT code_hash FROM recovery_codes WHERE user_id=%s", (b,))] == ["kept"]
        assert all(row["revoked"] for row in db.execute("SELECT revoked FROM devices WHERE user_id=%s", (b,)))
        again = browser(server, *new_session(db, b))
    assert server.get("/api/me", headers=again).json()["user"]["admin"]
    row = next(p for p in server.get("/api/people", headers=admin).json() if p["id"] == b)
    assert set(row["actions"]) == {"role", "disable", "password"}
    newest = history(server, admin)["items"][0]
    assert (newest["kind"], newest["actor_id"], newest["target_id"], newest["id"]) == ("enable", a, b, row["version"])


@pytest.mark.parametrize("how", ["lock", "lock of the version before", "role"])
def test_a_lock_or_a_lost_role_takes_the_open_invitations_with_it(server, how):
    _, admin = person(server, True)
    issuer, second = person(server, True)
    open_one = server.post("/api/people/invitations", headers=second).json()["token"]
    other = server.post("/api/people/invitations", headers=admin).json()["token"]

    def version():
        return next(p for p in server.get("/api/people", headers=admin).json() if p["id"] == issuer)["version"]

    def accept(token):
        return server.post("/api/auth/accept", headers=ORIGIN, json=dict(
            name="Alex", email="new@example.invalid", password=PHRASE, token=token)).status_code

    if how == "role":
        assert change(server, admin, issuer, "member").status_code == 200
        assert change(server, admin, issuer, "admin", version()).status_code == 200
    else:
        if how == "lock":
            assert server.post(f"/api/people/{issuer}/disable", headers=admin).status_code == 200
        else:
            with connection() as db:
                db.execute("UPDATE users SET active=false WHERE id=%s", (issuer,))
        assert server.post(f"/api/people/{issuer}/enable", headers=admin, json={"version": version()}).status_code == 200
    assert accept(open_one) == 400
    assert accept(other) == 200


@pytest.mark.parametrize("disable", [True, False])
def test_two_administrators_cannot_remove_each_other(server, disable):
    a, first = person(server, True)
    b, second = person(server, True)
    person(server, True, False)
    barrier = Barrier(2)

    def act(who):
        barrier.wait(timeout=5)
        if who and disable:
            return server.post(f"/api/people/{a}/disable", headers=second, timeout=5).status_code
        return change(server, second if who else first, a if who else b, "member").status_code

    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(act, [False, True]))
    assert sorted(codes) in ([200, 401], [200, 403])
    with connection() as db:
        assert len(db.execute("SELECT id FROM users WHERE admin AND active").fetchall()) == 1
    winner = [first, second][codes.index(200)]
    assert len(history(server, winner)["items"]) == 1


@pytest.mark.parametrize("size", [70, 201])
def test_all_accounts_in_name_and_id_order(server, size):
    _, admin = person(server, True)
    with connection() as db:
        db.execute("INSERT INTO users(id,name,email,password_hash) SELECT gen_random_uuid(),"
                   "CASE WHEN mod(n,3)=0 THEN 'Z' ELSE 'A' END,n||'@example.invalid','-' FROM generate_series(1,%s) n",
                   (size - 1,))
        expected = [str(row["id"]) for row in db.execute("SELECT id FROM users ORDER BY name,id")]
    seen = []
    while len(seen) < size:
        rows = server.get("/api/people", headers=admin, params={"after": seen[-1]} if seen else {}).json()
        assert 0 < len(rows) <= 200
        assert all(p["version"] == 0 for p in rows)
        seen.extend(p["id"] for p in rows)
    assert seen == expected


def test_failed_log_rolls_back_and_history_has_stable_pages(server):
    _, admin = person(server, True)
    b, member = person(server)
    with connection() as db:
        db.execute("ALTER TABLE people_history ADD CONSTRAINT refuse_write CHECK (false)")
    assert change(server, admin, b).status_code == 503
    assert not server.get("/api/me", headers=member).json()["user"]["admin"]
    assert history(server, admin)["items"] == []
    with connection() as db:
        db.execute("ALTER TABLE people_history DROP CONSTRAINT refuse_write")
    version = 0
    for index in range(9):
        assert change(server, admin, b, "member" if index % 2 else "admin", version).status_code == 200
        version = history(server, admin)["items"][0]["id"]
    first = history(server, admin)
    assert server.post(f"/api/people/{b}/disable", headers=admin).status_code == 200
    assert server.get("/api/me", headers=member).status_code == 401
    assert history(server, admin)["items"][0]["kind"] == "disable"
    second = history(server, admin, "?before=" + str(first["next"]))
    ids = [e["id"] for e in first["items"] + second["items"]]
    assert len(ids) == 9 and ids == sorted(set(ids), reverse=True) and second["next"] is None


def test_device_never_inherits_management(server):
    owner, user, device, _ = paired_mobile()
    _, admin = person(server, True)
    assert change(server, admin, user["id"]).status_code == 200
    assert owner.get("/api/me").json()["user"]["admin"]
    assert not device.get("/api/me").json()["user"]["admin"]
    assert device.get("/api/people/history").status_code == 403
    assert device.post(f"/api/people/{user['id']}/role", json={"role": "member", "version": 0}).status_code == 403


def test_inactive_admin_does_not_reopen_setup(server):
    person(server, True, False)
    status = server.get("/api/status").json()
    assert not status["ready"] and status["configured"]
    assert server.post("/api/auth/setup", headers=ORIGIN, json=dict(
        token=os.environ["LUMEN_SETUP_TOKEN"], email="new@example.invalid", name="New", password=PHRASE
    )).status_code == 409


def test_invitation_has_no_role_grant_or_secret_in_history(server):
    _, admin = person(server, True)
    issuer, second = person(server, True)
    result = server.post("/api/people/invitations", headers=second).json()
    assert result["expires_hours"] == 48
    events = history(server, admin)["items"]
    assert events[0]["kind"] == "invite" and result["token"] not in str(events)
    assert change(server, admin, issuer, "member").status_code == 200
    body = dict(name="Alex", email="new@example.invalid", password=PHRASE, token=result["token"], admin=True)
    assert server.post("/api/auth/accept", headers=ORIGIN, json=body).status_code == 400
    body["token"] = server.post("/api/people/invitations", headers=admin).json()["token"]
    assert server.post("/api/auth/accept", headers=ORIGIN, json=body).status_code == 200
    with connection() as db:
        assert not db.execute("SELECT admin FROM users WHERE email=%s", (body["email"],)).fetchone()["admin"]


def test_account_role_in_the_same_five_sessions_across_both_changes(server, record_property):
    from test_auth import account
    from test_desktop_seat import app_session, bearer, keyed_device

    actor, admin = person(server, True)
    owner, user, mobile, phone = paired_mobile()
    uid = str(user["id"])
    path = f"/api/devices/{phone}/data-access"
    assert owner.put(path, json={"areas": ["notes"], "revision": owner.get(path).json()["revision"]}).status_code == 200
    own = owner.post("/api/documents", json={"title": "Mine", "body": "Private"}).json()["id"]
    foreign, _ = account()
    other = foreign.post("/api/documents", json={"title": "Other", "body": "Private"}).json()["id"]
    sessions = [(owner, {}, True), (mobile, dict(device_kind="mobile", device_id=phone, capabilities=["notes"]), True)]
    for mode in ("personal", "device", "expired"):
        device = keyed_device(owner, capabilities=["notes"])
        token = bearer(device["token"])
        window, _ = app_session(token if mode == "device" else bearer(device["seat_token"]), user, device, "notes")
        if mode == "expired":
            with connection() as db:
                db.execute("UPDATE devices SET confirmed_until=now()-interval '1 second' WHERE id=%s", (device["id"],))
        sessions.append((window, dict(device_kind="desktop", device_id=device["id"], desktop_app="notes",
                                      capabilities=["notes"]), mode == "personal"))
    with connection() as db:
        db.execute("INSERT INTO installation_setup(user_id) VALUES(%s)", (uid,))

    def snapshot():
        with connection() as db:
            return db.execute("""SELECT
                (SELECT jsonb_agg(ROW(id,name,email,admin,active) ORDER BY id) FROM users) AS accounts,
                (SELECT jsonb_agg(ROW(id,capabilities,permissions_revision,revoked,confirmed_until) ORDER BY id)
                 FROM devices) AS grants,
                (SELECT jsonb_agg(h ORDER BY id) FROM people_history h) AS history""").fetchone()

    version = 0
    for step, role in enumerate(("member", "admin", "member")):
        if step:
            assert change(server, admin, uid, role, version).status_code == 200
            version = history(server, admin)["items"][0]["id"]
        before = snapshot()
        for index, (client, binding, personal) in enumerate(sessions):
            response = client.get("/api/me")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            record_property(f"timing_{step}_{index}", response.headers["server-timing"])
            profile = response.json()
            me = profile["user"]
            if personal:
                assert me.pop("account_role") == role
            else:
                assert "account_role" not in me
            manages = client is owner and role == "admin"
            assert me.pop("csrf") == client.headers["X-Lumen-CSRF"]
            # Nothing has said her zone yet (tests/test_account_zone.py): every session is asked for it.
            assert profile.pop("time_zone_missing") is True
            assert profile.pop("language_missing") is True
            assert profile.pop("text_languages_missing") is True
            assert profile == dict(user=dict(id=uid, name=user["name"], email=user["email"], admin=manages, **binding),
                                   can_create=True, installation_pending=manages)
            assert client.get("/api/documents/" + own).status_code == 200
            assert client.get("/api/documents/" + other).status_code == 404
            if not manages:
                assert client.get("/api/people").status_code == 403
                assert client.get("/api/people/history").status_code == 403
                assert client.post("/api/people/invitations", json={}).status_code == 403
                assert client.post(f"/api/people/{actor}/role", json=dict(role="member", version=0)).status_code == 403
                assert client.post(f"/api/people/{actor}/disable", json=dict(version=0)).status_code == 403
        assert snapshot() == before
    assert len(history(server, admin)["items"]) == 2
    for path in ("/api/status", "/api/people", "/api/people/history"):
        result = server.get(path, headers=admin)
        assert result.status_code == 200 and "account_role" not in result.text
    for path in ("/bridge/me", "/bridge/connection"):
        result = token.get(path)
        assert result.status_code == 200 and "account_role" not in result.text
    assert server.post(f"/api/people/{uid}/disable", headers=admin, json=dict(version=version)).status_code == 200
    for client, _, _ in sessions:
        response = client.get("/api/me")
        assert response.status_code == 401 and "account_role" not in response.text


def test_profile_never_guesses_role_without_matching_identity(server):
    from psycopg import sql

    uid, admin = person(server, True)
    other, _ = person(server)
    assert server.get("/api/me", headers=admin).json()["user"]["account_role"] == "admin"
    # Simulate loss or mismatch of the transaction context in this disposable database only.
    for identity in (other, None):
        with connection() as db:
            db.execute(sql.SQL("CREATE OR REPLACE FUNCTION lumen_uid() RETURNS uuid LANGUAGE sql STABLE "
                               "AS $$ SELECT {}::uuid $$").format(sql.Literal(identity)))
        response = server.get("/api/me", headers=admin)
        assert response.status_code == 200 and response.json()["user"]["id"] == uid
        assert "account_role" not in response.text
