"""Explicit Q02-only real Mobile-session authorization qualification.

This module is not discovered by the normal test_*.py suite. Use the existing
private qualification harness; never point it at a personal/deployed database.
Only the final HTTPS service request is synthetic; auth, CSRF, device grants,
request/task guards and PostgreSQL RLS use their production implementations.
"""

import json
import os
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict
import pytest


def _require_private_q02():
    # No app/helper import or fixture access may precede this fail-closed gate.
    # Parse only: conninfo_to_dict does not connect to PostgreSQL.
    try:
        run = Path("/qualification/run").resolve(strict=True)
        home = os.environ.get("HOME", "")
        dsn = os.environ.get("LUMEN_DATABASE_URL", "")
        if (run != Path("/qualification/run") or not run.is_dir()
                or run.stat().st_uid != os.getuid() or run.stat().st_mode & 0o077
                or not home or len(home.encode()) > 4096 or not dsn or len(dsn.encode()) > 4096
                or Path("/home/user/.ssh").exists()):
            raise ValueError
        home_path = Path(home).resolve(strict=True)
        options = conninfo_to_dict(dsn)
        host = options.get("host", "")
        if (not home_path.is_dir() or not home_path.is_relative_to(run)
                or not host.startswith("/") or "," in host or options.get("hostaddr")
                or options.get("service") or any(os.environ.get(key) for key in (
                    "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE",
                ))):
            raise ValueError
        socket = Path(host).resolve(strict=True)
        if not socket.is_dir() or not socket.is_relative_to(run):
            raise ValueError
    except Exception:
        # Never echo connection strings, paths supplied in configuration or parser errors.
        raise RuntimeError("Use the owned private Q02 qualification harness only") from None


_require_private_q02()

# These side-effecting imports deliberately follow the private-run gate.
from server import vault_catalogue as vault  # noqa: E402
from server.db import connection  # noqa: E402
from test_auth import account  # noqa: E402
from test_mobile_login import phone  # noqa: E402
from test_vault_catalogue import ORIGIN, SECRET, credential, request, setup  # noqa: E402


@pytest.fixture(autouse=True)
def _synthetic_vault_destination(vault_storage):
    """Reuse the existing disposable storage/marker fixture for every case."""


def _login(user):
    mobile = phone()
    response = mobile.post(
        "/api/auth/mobile/password",
        json={"email": user["email"], "password": "a sufficiently long test phrase"},
    )
    assert response.status_code == 200
    assert mobile.cookies.get("lumen_session")
    assert "httponly" in response.headers["set-cookie"].lower()
    csrf = response.json()["csrf"]
    assert isinstance(csrf, str) and csrf
    mobile.headers["X-Lumen-CSRF"] = csrf
    response = mobile.get("/api/me")
    assert response.status_code == 200
    profile = response.json()["user"]
    assert profile["id"] == str(user["id"])
    assert profile["admin"] is False
    assert profile["device_kind"] == "mobile" and profile["device_id"]
    assert "vault_sync" in profile["capabilities"]
    return mobile, profile


def _service(monkeypatch):
    calls = []

    def synthetic_https(parsed, method, path, data, headers, **kwargs):
        assert parsed.scheme == "https" and parsed.geturl() == ORIGIN
        assert method == "POST" and path == "/api/items"
        assert json.loads(data) == {"name": "sample"}
        assert headers["Authorization"] == "Bearer " + SECRET
        calls.append((method, path))  # No credential/body retention in evidence.
        return 200, {"content-type": "application/json"}, b'{"saved":true}'

    monkeypatch.setattr(vault.service_access, "https_request", synthetic_https)
    return calls


def _not_secret(response):
    assert SECRET not in response.text
    assert "token_secret" not in response.text


def test_real_mobile_cookie_csrf_rls_and_one_use_approval(monkeypatch):
    owner, user, catalogue, entry = setup(monkeypatch)
    calls = _service(monkeypatch)
    pending = request(owner, user, entry)
    base = "/api/vault/assistant/requests/" + str(pending["id"])
    mobile, _ = _login(user)
    listing = mobile.get("/api/vault/assistant/catalogue?scope=personal")
    assert listing.status_code == 200
    assert listing.json()[0]["entries"] == [entry]
    assert listing.json()[0]["version_id"] == catalogue["version_id"]
    _not_secret(listing)
    summary = mobile.get("/api/vault/assistant/requests?scope=personal&summary=true")
    assert summary.status_code == 200
    row = next(row for row in summary.json() if row["id"] == str(pending["id"]))
    assert row["state"] == "pending" and row["expired"] is False
    assert row["scope"] == "personal" and row["entry_id"] == entry["id"]
    assert row["version_id"] == catalogue["version_id"] and "result" not in row
    _not_secret(summary)

    _, outsider = account()
    other, _ = _login(outsider)
    for path in (
        "/api/vault/assistant/catalogue?scope=personal",
        "/api/vault/assistant/requests?scope=personal&summary=true",
    ):
        response = other.get(path)
        assert response.status_code == 200 and response.json() == []
    assert other.post(base + "/approve", json=credential()).status_code == 409
    # Decline is intentionally idempotent; RLS prevents changing another user's row.
    assert other.post(base + "/decline", json={}).status_code == 200
    assert mobile.get(base).json()["state"] == "pending"
    assert calls == []
    assert mobile.post(
        base + "/approve", json=credential(), headers={"X-Lumen-CSRF": owner.headers["X-Lumen-CSRF"]}
    ).status_code == 403
    assert calls == []

    approved = mobile.post(base + "/approve", json=credential())
    assert approved.status_code == 200
    assert approved.json()["state"] == "completed"
    assert approved.json()["result"] == {
        "http_status": 200, "data": {"saved": True}, "untrusted_content": True
    }
    _not_secret(approved)
    assert len(calls) == 1
    assert mobile.post(base + "/approve", json=credential()).status_code == 409
    assert len(calls) == 1
    _not_secret(mobile.get(base))

    declined = request(owner, user, entry)
    declined_base = "/api/vault/assistant/requests/" + str(declined["id"])
    assert mobile.post(declined_base + "/decline", json={}).status_code == 200
    assert mobile.post(declined_base + "/decline", json={}).status_code == 200
    assert mobile.get(declined_base).json()["state"] == "declined"
    assert mobile.post(declined_base + "/approve", json=credential()).status_code == 409
    assert len(calls) == 1
    _not_secret(mobile.get("/api/vault/assistant/requests?scope=personal&summary=true"))


def test_real_mobile_capability_revoke_and_session_expiry_prevent_dispatch(monkeypatch):
    calls = _service(monkeypatch)
    for mode, expected in (("capability", 403), ("device", 401), ("expiry", 401)):
        owner, user, _, entry = setup(monkeypatch)
        pending = request(owner, user, entry)
        base = "/api/vault/assistant/requests/" + str(pending["id"])
        mobile, profile = _login(user)
        identity = profile["device_id"]
        assert mobile.get("/api/vault/assistant/requests?scope=personal&summary=true").status_code == 200
        if mode == "capability":
            path = "/api/devices/" + identity + "/data-access"
            current = owner.get(path)
            assert current.status_code == 200
            value = current.json()
            assert "vault_sync" in value["areas"]
            changed = owner.put(path, json={
                "areas": [area for area in value["areas"] if area != "vault_sync"],
                "revision": value["revision"],
            })
            assert changed.status_code == 200
            assert "vault_sync" not in mobile.get("/api/me").json()["user"]["capabilities"]
        elif mode == "device":
            assert owner.delete("/api/auth/mobile/sessions/" + identity).status_code == 200
            assert mobile.get("/api/me").status_code == 401
        else:
            # Explicit clock fixture only; login-created device/session rows are never fabricated.
            with connection() as db:
                rows = db.execute(
                    "UPDATE sessions SET expires=now()-interval '1 second' "
                    "WHERE user_id=%s AND device_id=%s AND csrf=%s RETURNING device_id",
                    (user["id"], identity, mobile.headers["X-Lumen-CSRF"]),
                ).fetchall()
            assert len(rows) == 1 and str(rows[0]["device_id"]) == identity
            assert mobile.get("/api/me").status_code == 401
        for path in (
            "/api/vault/assistant/catalogue?scope=personal",
            "/api/vault/assistant/requests?scope=personal&summary=true",
            base,
        ):
            response = mobile.get(path)
            assert response.status_code == expected, mode
            _not_secret(response)
        for action, body in (("approve", credential()), ("decline", {})):
            response = mobile.post(base + "/" + action, json=body)
            assert response.status_code == expected, mode
            _not_secret(response)
        assert calls == []
        assert owner.get(base).json()["state"] == "pending"


def test_normal_mobile_profile_rejects_seven_admin_storage_operations(monkeypatch, vault_storage):
    from uuid import uuid4

    from server import storage_assistant
    from server.identity import create_user

    owner, user, catalogue, _ = setup(monkeypatch)
    mobile, _ = _login(user)
    # New synthetic administrator only; never elevate an existing user's role.
    admin_user = create_user(
        uuid4().hex + "@test.invalid", "Synthetic administrator",
        "a sufficiently long test phrase", admin=True,
    )
    admin_browser = phone()
    login = admin_browser.post("/api/auth/login", json={
        "email": admin_user["email"], "password": "a sufficiently long test phrase",
    })
    assert login.status_code == 200 and admin_browser.cookies.get("lumen_session")
    admin_browser.headers["X-Lumen-CSRF"] = login.json()["csrf"]
    assert admin_browser.get("/api/me").json()["user"]["admin"] is True
    assert admin_browser.get("/api/storage").status_code == 200
    admin_mobile, _ = _login(admin_user)  # Same owner, real Mobile session: admin is False.
    calls = _service(monkeypatch)

    def no_model(*args, **kwargs):
        pytest.fail("Normal Mobile profile must be denied before model/config access")

    monkeypatch.setattr(storage_assistant.engine, "load_config", no_model)
    monkeypatch.setattr(storage_assistant.engine, "respond", no_model)
    # Normal Vault storage status is allowed; administration is a separate profile.
    assert mobile.get("/api/vault/storage").status_code == 200
    assert admin_mobile.get("/api/vault/storage").status_code == 200
    operations = [
        ("GET", "/api/storage", None),
        ("POST", "/api/storage/targets", {"name": "Synthetic", "kind": "filesystem", "root": "vault-fixture"}),
        ("PUT", "/api/storage/targets/" + vault_storage + "/limits", {
            "budget_bytes": 1048576, "reserve_bytes": 0, "reserve_percent": 0,
        }),
        ("PUT", "/api/storage/classes/vault", {"target_id": vault_storage}),
        ("GET", "/api/vault/storage/migration", None),
        ("POST", "/api/vault/storage/migrate/personal/" + catalogue["version_id"], {}),
        ("POST", "/api/storage/assistant/turn", {
            "message": "Synthetic", "token": "", "kind": "filesystem", "language": "en",
        }),
    ]
    for client in (mobile, admin_mobile):
        for method, path, body in operations:
            response = client.request(method, path, **({"json": body} if body is not None else {}))
            assert response.status_code == 403, (method, path)
            _not_secret(response)
    assert len(operations) == 7 and calls == []
    assert owner.get("/api/vault/assistant/catalogue?scope=personal").json()[0]["version_id"] == catalogue["version_id"]
