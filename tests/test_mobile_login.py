import secrets
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from test_auth import account


def phone():
    return TestClient(app, headers={"Origin": "http://testserver"}, client=(secrets.token_hex(12), 50000))


def start(browser):
    response = browser.post("/api/auth/mobile", json={})
    assert response.status_code == 200
    ticket = response.json()
    return ticket, {"token": ticket["token"], "verifier": secrets.token_hex(32)}


def test_qr_requires_matching_verifier_and_browser_confirmation():
    browser, user = account()
    ticket, body = start(browser)
    mobile = phone()
    assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 403
    assert browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={}).status_code == 409
    claim = mobile.post("/api/auth/mobile/claim", json=body)
    assert claim.status_code == 200
    assert mobile.post("/api/auth/mobile/claim", json=body).json() == claim.json()
    assert browser.get(f"/api/auth/mobile/{ticket['id']}").json()["check_code"] == claim.json()["check_code"]
    assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 202
    assert mobile.get("/api/me").status_code == 401
    stolen = {**body, "verifier": secrets.token_hex(32)}
    assert mobile.post("/api/auth/mobile/claim", json=stolen).status_code == 409
    assert mobile.post("/api/auth/mobile/exchange", json=stolen).status_code == 403
    assert browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={}).status_code == 200
    exchange = mobile.post("/api/auth/mobile/exchange", json=body)
    assert exchange.status_code == 200
    assert "httponly" in exchange.headers["set-cookie"].lower()
    assert mobile.get("/api/me").json()["user"]["id"] == str(user["id"])
    assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 410
    assert browser.get(f"/api/auth/mobile/{ticket['id']}").json()["state"] == "connected"
    sessions = browser.get("/api/auth/mobile/sessions").json()
    assert [s["id"] for s in sessions] == [ticket["id"]]
    assert sessions[0]["created"] < sessions[0]["expires"]
    assert set(sessions[0]) == {"id", "created", "expires"}
    assert browser.delete(f"/api/auth/mobile/sessions/{ticket['id']}").status_code == 200
    assert mobile.get("/api/me").status_code == 401


def test_mobile_grant_is_bound_to_browser_and_account():
    browser, _ = account()
    other, _ = account()
    ticket, body = start(browser)
    mobile = phone()
    assert mobile.post("/api/auth/mobile", json={}).status_code == 401
    assert other.get(f"/api/auth/mobile/{ticket['id']}").status_code == 410
    assert other.post(f"/api/auth/mobile/{ticket['id']}/approve", json={}).status_code == 410
    assert mobile.post("/api/auth/mobile/claim", json=body).status_code == 200
    csrf = browser.headers.pop("X-Lumen-CSRF")
    assert browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={}).status_code == 403
    browser.headers["X-Lumen-CSRF"] = csrf
    assert browser.post("/api/auth/logout").status_code == 200
    assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 410


def test_expiry_cancel_disable_and_replacement_fail_closed():
    for mode in ("expiry", "cancel", "disable", "replace", "parent_expiry"):
        browser, user = account()
        ticket, body = start(browser)
        mobile = phone()
        mobile.post("/api/auth/mobile/claim", json=body)
        browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={})
        if mode == "cancel":
            browser.delete(f"/api/auth/mobile/{ticket['id']}")
        elif mode == "replace":
            start(browser)
        else:
            with connection() as db:
                if mode == "expiry":
                    db.execute("UPDATE mobile_logins SET expires=now()-interval '1 second' WHERE id=%s", (ticket["id"],))
                elif mode == "disable":
                    db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
                else:
                    db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE user_id=%s", (user["id"],))
        assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 410, mode


def test_concurrent_exchange_creates_only_one_mobile_session():
    browser, user = account()
    ticket, body = start(browser)
    phone().post("/api/auth/mobile/claim", json=body)
    browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={})
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: phone().post("/api/auth/mobile/exchange", json=body).status_code, range(2)))
    assert sorted(codes) == [200, 410]
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM sessions WHERE user_id=%s AND mobile_id IS NOT NULL", (user["id"],)).fetchone()["n"] == 1


def test_cancel_after_exchange_preserves_device_and_session():
    browser, _ = account()
    ticket, body = start(browser)
    mobile = phone()
    mobile.post("/api/auth/mobile/claim", json=body)
    browser.post(f"/api/auth/mobile/{ticket['id']}/approve", json={})
    assert mobile.post("/api/auth/mobile/exchange", json=body).status_code == 200
    assert browser.delete(f"/api/auth/mobile/{ticket['id']}").status_code == 200
    assert mobile.get("/api/me").status_code == 200
    assert browser.get(f"/api/auth/mobile/{ticket['id']}").json()["state"] == "connected"
    with connection() as db:
        row = db.execute("SELECT revoked,disconnected_at FROM devices WHERE id=%s", (ticket["id"],)).fetchone()
        assert not row["revoked"] and row["disconnected_at"] is None


def test_origin_and_validation_never_echo_token():
    mobile = phone()
    body = {"token": "private-invalid-token", "verifier": "private-invalid-verifier"}
    response = mobile.post("/api/auth/mobile/claim", json=body)
    assert response.status_code == 422
    assert "private-invalid" not in response.text
    assert mobile.post("/api/auth/mobile/claim", json=body, headers={"Origin": "https://evil.invalid"}).status_code == 403
