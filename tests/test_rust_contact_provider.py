"""Native contact consent, private snapshots and bounded provider transport."""
from uuid import UUID, uuid4, uuid5

from database import connection
from test_auth import account
from test_inbox_provider_contacts import connected
from test_inbox_oauth import provider as provider
from test_rust_api import auth, rust_server as rust_server
from test_calendar import dav_server as dav_server


def test_native_contact_status_and_disconnect_preserve_mail(provider, request):
    owner, user, mail, original = connected(provider)
    other, _ = account()
    native = request.getfixturevalue("rust_server")
    path = "/api/inbox/accounts/" + mail["id"] + "/contacts"
    result = native.get(path, headers=auth(owner))
    assert result.status_code == 200, result.text
    assert result.json() == owner.get(path).json()
    assert native.get(path, headers=auth(other)).status_code == 404
    contact = {"id": str(uuid4()), "name": "Own Contact", "email": "own@example.test"}
    assert native.post("/api/inbox/contacts", headers=auth(owner), json=contact).status_code == 200
    revision = result.json()["revision"]
    assert native.delete(path, headers=auth(owner), params={"revision": revision + 1}).status_code == 409
    assert native.delete(path, headers=auth(other), params={"revision": revision}).status_code == 404
    deleted = native.delete(path, headers=auth(owner), params={"revision": revision})
    assert deleted.status_code == 200 and deleted.json() == {"ok": True}, deleted.text
    assert native.get(path, headers=auth(owner)).json() == {"connected": False, "revision": 0, "pending": False, "scanned": 0, "synced": None}
    assert native.get("/api/inbox/contacts/" + contact["id"], headers=auth(owner)).json()["name"] == contact["name"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)).fetchone()["config_cipher"] == original


def test_native_contact_provider_tls_contract(provider, dav_server, monkeypatch, tmp_path):
    import json
    import os
    import subprocess
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from test_rust_access import rust_test_database_url

    owner, user, mail, original_mail = connected(provider)
    other, _ = account()
    normal = [
        {"resourceName": "people/a", "names": [{"displayName": " Alice\tExample "}], "emailAddresses": [{"value": "alice@example.test"}]},
        {"resourceName": "people/b", "emailAddresses": [{"value": "BOB@example.test"}, {"value": "broken"}]},
        {"resourceName": "https://invalid.test/", "emailAddresses": [{"value": "bad@example.test"}]},
        {"resourceName": "people/empty", "emailAddresses": []},
        {"resourceName": "people/a", "names": [{"displayName": "Alice"}], "emailAddresses": [{"value": "alice@example.test"}]},
    ]
    round_number = 0
    calls = []

    def handle(path, headers):
        nonlocal round_number
        assert headers["Authorization"] == "Bearer synthetic-access"
        query = parse_qs(urlsplit(path).query)
        assert query["personFields"] == ["names,emailAddresses,phoneNumbers,organizations"]
        assert query["pageSize"] == ["100"]
        calls.append(path)
        fault = query.get("fault", [""])[0]
        if fault == "redirect":
            return 302, {"Location": "https://outside.invalid/"}, b""
        if fault == "auth":
            return 401, {}, b"secret-provider-error"
        if fault == "malformed":
            return 200, {}, b"{"
        if fault == "oversized":
            return 200, {}, b"x" * (2 * 1024 * 1024 + 1)
        if fault == "loop":
            return 200, {}, json.dumps({"connections": [], "nextPageToken": "repeat"}).encode()
        if fault == "invalid-token":
            return 200, {}, json.dumps({"connections": [], "nextPageToken": []}).encode()
        if fault == "change-account":
            with connection(user["id"]) as db:
                db.execute("UPDATE mail_accounts SET revision=revision+1 WHERE id=%s", (mail["id"],))
            return 200, {}, b'{"connections":[]}'
        if fault == "limit":
            return 200, {}, json.dumps({"connections": [normal[0]] * 100, "nextPageToken": "too-many"}).encode()
        if fault == "bulk":
            return 200, {}, json.dumps({"connections": [{"resourceName": "people/p" + str(i), "names": [{"displayName": "Person " + str(i)}], "emailAddresses": [{"value": f"p{i}-{j}@example.test"} for j in range(10)]} for i in range(100)]}).encode()
        cursor = query.get("pageToken", [None])[0]
        if cursor is None:
            round_number += 1
            person = {"resourceName": "people/a" if round_number == 1 else "people/b", "names": [{"displayName": "Alice" if round_number == 1 else "Changed Bob"}], "emailAddresses": [{"value": "alice@example.test" if round_number == 1 else "bob@example.test"}]}
            return 200, {}, json.dumps({"connections": [person], "nextPageToken": "next+/=&" if round_number == 1 else "last"}).encode()
        if cursor == "next+/=&":
            return 200, {}, json.dumps({"connections": [{"resourceName": "people/b", "names": [{"displayName": "Bob"}], "emailAddresses": [{"value": "bob@example.test"}]}]}).encode()
        assert cursor == "last"
        return 200, {}, b'{"connections":[]}'

    dav_server["data"]["get_handler"] = handle
    # The established normalization: valid people/* resources, bounded fields, last duplicate wins.
    blank = dict(organization="", phone="", note="", favorite=False)
    expected = {str(uuid5(UUID(mail["id"]), "people/a:alice@example.test")): dict(name="Alice", email="alice@example.test", **blank),
                str(uuid5(UUID(mail["id"]), "people/b:bob@example.test")): dict(name="BOB@example.test", email="BOB@example.test", **blank)}
    fixture = tmp_path / "native-contacts.json"
    fixture.touch(mode=0o600)
    url = rust_test_database_url()
    fixture.write_text(json.dumps({
        "url": url, "headers": dict(auth(owner)), "other_headers": dict(auth(other)), "account": mail["id"],
        "base": "https://{host}:{port}/v1/people/me/connections".format(**dav_server["target"]),
        "fields": [{"input": normal, "expected": expected}],
    }))
    try:
        result = subprocess.run(
            ["cargo", "test", "--locked", "--manifest-path", "rust/Cargo.toml", "--lib", "contact_provider_contract", "--", "--ignored", "--test-threads=1"],
            cwd=Path(__file__).resolve().parents[1], env={**os.environ, "CARGO_INCREMENTAL": "0", "LUMEN_RUST_TEST_FIXTURE": str(fixture)}, capture_output=True, text=True, timeout=180,
        )
        output = result.stdout + result.stderr
        for secret in (url, owner.cookies.get("lumen_session"), other.cookies.get("lumen_session"), "synthetic-access", "synthetic-refresh", "synthetic-client-secret"):
            assert secret not in output
        assert result.returncode == 0, output
        assert "1 passed" in output and "0 ignored" in output
        assert round_number == 2
        assert len(calls) == 14
        with connection(user["id"]) as db:
            assert db.execute("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)).fetchone()["config_cipher"] == original_mail
    finally:
        fixture.unlink()


def test_native_contact_binding_and_paired_revocation(provider, request, monkeypatch, tmp_path):
    import oauth_tokens as inbox_oauth
    from test_desktop_inbox import connect

    # One service key for the Python OAuth seam and the native owner.
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user, mail, original = connected(provider)
    device, desktop = connect(owner, user)
    native = request.getfixturevalue("rust_server")
    path = "/api/inbox/accounts/" + mail["id"] + "/contacts"
    assert native.get(path, headers=auth(desktop)).status_code == 200
    assert owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}).status_code == 200
    assert native.get(path, headers=auth(desktop)).status_code == 403
    assert native.delete(path, headers=auth(desktop), params={"revision": 1}).status_code == 403
    with connection(user["id"]) as db:
        cipher = db.execute("SELECT config_cipher FROM inbox_contact_sources WHERE account_id=%s", (mail["id"],)).fetchone()["config_cipher"]
        cfg = inbox_oauth.decrypt(cipher)
        cfg["purpose"] = "mail"
        db.execute("UPDATE inbox_contact_sources SET config_cipher=%s WHERE account_id=%s", (inbox_oauth.encrypt(cfg), mail["id"]))
    result = native.post(path + "/sync", headers=auth(owner), json={"revision": 1})
    assert result.status_code == 409, result.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)).fetchone()["config_cipher"] == original
