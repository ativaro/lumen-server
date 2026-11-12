import uuid
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection, migrate
from server.identity import create_user, new_session


def account():
    """A browser session in the stored format; the login route itself is covered natively."""
    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Test", "a sufficiently long test phrase")
    client = TestClient(app, client=(uuid.uuid4().hex, 50000))
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    client.cookies.set("lumen_session", token)
    client.headers.update({"Origin": "http://testserver", "X-Lumen-CSRF": csrf})
    return client, user


def test_login_logout_and_csrf():
    client, user = account()
    assert client.get("/api/me").json()["user"]["id"] == str(user["id"])
    csrf = client.headers.pop("X-Lumen-CSRF")
    assert client.post("/api/auth/logout").status_code == 403
    client.headers["X-Lumen-CSRF"] = csrf
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/me").status_code == 401


def test_non_admin_cannot_invite_or_read_another_account():
    client, user = account()
    other, person = account()
    assert client.post("/api/people/invitations", json={}).status_code == 403
    response = client.get('/api/me').json()
    assert str(person['id']) not in str(response)
    assert 'data_owner' not in response['user'] and 'workspace_id' not in response['user']


def test_invitation_is_single_use():
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    invite = client.post("/api/people/invitations", json={}).json()["token"]
    payload = {
        "token": invite,
        "email": uuid.uuid4().hex + "@test.invalid",
        "name": "Invited",
        "password": "another long test phrase",
    }
    guest = TestClient(app)
    assert (
        guest.post("/api/auth/accept", json=payload, headers={"Origin": "http://testserver"}).status_code
        == 200
    )
    assert (
        guest.post("/api/auth/accept", json=payload, headers={"Origin": "http://testserver"}).status_code
        == 400
    )


def test_totp_recovery_revokes_sessions_and_devices():
    import pyotp
    from server.engine import cipher

    client, user = account()
    secret = pyotp.random_base32()
    with connection() as db:
        db.execute(
            "UPDATE users SET totp_cipher=%s WHERE id=%s",
            (cipher().encrypt(secret.encode()).decode(), user["id"]),
        )
    guest = TestClient(app, headers={"Origin": "http://testserver"})
    payload = {"email": user["email"], "password": "a sufficiently long test phrase"}
    assert guest.post("/api/auth/login", json=payload).status_code == 401
    payload["code"] = pyotp.TOTP(secret).now()
    assert guest.post("/api/auth/login", json=payload).status_code == 200
    assert guest.post("/api/auth/login", json=payload).status_code == 401
    from server.identity import digest

    recovery = "A1B2C3D4E5F607182930ABCD"
    with connection() as db:
        db.execute("INSERT INTO recovery_codes VALUES (%s,%s)", (user["id"], digest(recovery)))
    pair = client.post("/api/devices", json={"name": "Recovery device"}).json()
    response = guest.post(
        "/api/auth/recover",
        json={"email": user["email"], "code": recovery, "password": "my recovered long passphrase"},
    )
    assert response.status_code == 200
    assert client.get("/api/me").status_code == 401
    assert (
        guest.post(
            "/api/auth/recover",
            json={"email": user["email"], "code": recovery, "password": "my recovered long passphrase"},
        ).status_code
        == 403
    )
    assert (
        TestClient(app, headers={"Authorization": "Bearer " + pair["token"]}).get("/bridge/me").status_code
        == 401
    )
