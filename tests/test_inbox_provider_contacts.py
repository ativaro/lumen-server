from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server import inbox_oauth as oauth, inbox_provider_contacts as contacts
from test_auth import account
from test_inbox_oauth import provider as provider, begin, finish_callback


def connected(state):
    owner, user = account()
    flow, browser, params = begin(owner, state)
    finish_callback(browser, params)
    mail = owner.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json=dict(title="QA Google", store_credentials=True),
    ).json()
    with connection(user["id"]) as db:
        original = db.execute(
            "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
        ).fetchone()["config_cipher"]
    result = owner.post("/api/inbox/oauth/google/start", json=dict(account_id=mail["id"], purpose="contacts"))
    assert result.status_code == 200, result.text
    flow = result.json()
    browser = TestClient(app)
    launch = browser.get(flow["launch_url"], follow_redirects=False)
    params = parse_qs(urlsplit(launch.headers["location"]).query)
    assert params["scope"] == [oauth.CONTACT_SCOPE] and "mail.google.com" not in params["scope"][0]
    state["nonce"] = params["nonce"][0]
    state["token_changes"] = {"scope": oauth.CONTACT_SCOPE}
    finish_callback(browser, params)
    confirm = owner.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json=dict(title="QA Google", store_credentials=True),
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["revision"] == mail["revision"]
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == original
        )
    return owner, user, mail, original


def person(identity, email, name="QA Person"):
    return dict(
        resourceName="people/" + identity, names=[dict(displayName=name)], emailAddresses=[dict(value=email)]
    )


def test_contacts_require_separate_consent_and_publish_complete_private_snapshots(provider, monkeypatch):
    owner, user, mail, mail_token = connected(provider)
    path = "/api/inbox/accounts/" + mail["id"] + "/contacts"
    other, stranger = account()
    assert other.get(path).status_code == 404
    first = owner.get(path).json()
    assert first["connected"] and first["synced"] is None and "synthetic" not in str(first)
    pages = iter(
        [
            ([person("a", "alice@example.test", "Alice")], "next-page"),
            ([person("b", "bob@example.test", "Bob")], None),
        ]
    )
    monkeypatch.setattr(contacts, "page", lambda *args: next(pages))
    initial = owner.post(path + "/sync", json={"revision": first["revision"]})
    assert initial.status_code == 200, initial.text
    assert initial.json()["pending"] and owner.get("/api/inbox/contacts/discovered").json()["items"] == []
    complete = owner.post(path + "/sync", json={"revision": initial.json()["revision"]}).json()
    assert not complete["pending"] and complete["scanned"] == 2
    people = owner.get("/api/inbox/contacts/discovered").json()["items"]
    assert {row["email"] for row in people} == {"alice@example.test", "bob@example.test"}
    assert other.get("/api/inbox/contacts/discovered").json()["items"] == []
    assert owner.get("/api/inbox/recipients?query=alice").json()[0]["email"] == "alice@example.test"
    manual = dict(id=str(uuid4()), name="Own Alice", email="alice@example.test")
    assert owner.post("/api/inbox/contacts", json=manual).status_code == 200
    monkeypatch.setattr(
        contacts, "page", lambda *args: ([person("b", "bob@example.test", "Changed Bob")], "last")
    )
    pending = owner.post(path + "/sync", json={"revision": complete["revision"]}).json()
    assert owner.get("/api/inbox/contacts/discovered").json()["items"][0]["name"] == "Bob"

    def fail(*args):
        raise ValueError("synthetic-provider-secret-must-not-escape")

    monkeypatch.setattr(contacts, "page", fail)
    failed = owner.post(path + "/sync", json={"revision": pending["revision"]})
    assert failed.status_code == 502 and "synthetic-provider-secret" not in failed.text
    assert owner.get("/api/inbox/contacts/discovered").json()["items"][0]["name"] == "Bob"
    monkeypatch.setattr(contacts, "page", lambda *args: ([], None))
    done = owner.post(path + "/sync", json={"revision": pending["revision"]}).json()
    assert owner.get("/api/inbox/contacts/discovered").json()["items"][0]["name"] == "Changed Bob"
    assert owner.get("/api/inbox/contacts").json()["items"][0]["name"] == "Own Alice"
    assert owner.delete(path + "?revision=" + str(done["revision"])).status_code == 200
    assert not owner.get(path).json()["connected"]
    assert owner.get("/api/inbox/contacts").json()["items"][0]["email"] == "alice@example.test"
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == mail_token
        )


def test_contact_cache_never_accepts_foreign_binding_and_rechecks_native_grants(provider, monkeypatch, request):
    from psycopg.errors import InsufficientPrivilege
    # The native app exchange starts the owner; it must hold the service key before settings are encrypted.
    request.getfixturevalue("rust_server")
    from test_desktop_inbox import connect

    owner, user, mail, _ = connected(provider)
    foreign, stranger = account()
    with pytest.raises(InsufficientPrivilege):
        with connection(stranger["id"]) as db:
            db.execute(
                "INSERT INTO inbox_provider_contacts(id,account_id,user_id,scan_id,payload) VALUES(%s,%s,%s,%s,'{}')",
                (uuid4(), mail["id"], stranger["id"], uuid4()),
            )
    device, native = connect(owner, user, ["inbox"])
    path = "/api/inbox/accounts/" + mail["id"] + "/contacts"
    assert native.get(path).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert native.get(path).status_code == 403
    assert native.get("/api/inbox/contacts/discovered").status_code == 403
    state = owner.get(path).json()

    def changed(*args):
        assert owner.delete(path + "?revision=" + str(state["revision"])).status_code == 200
        return [person("a", "alice@example.test")], None

    monkeypatch.setattr(contacts, "page", changed)
    assert owner.post(path + "/sync", json={"revision": state["revision"]}).status_code == 409
    assert owner.get("/api/inbox/contacts/discovered").json()["items"] == []


def test_contacts_refresh_uses_its_own_scope_and_never_mail_tokens(provider, monkeypatch):
    import time

    owner, user, mail, original = connected(provider)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT config_cipher FROM inbox_contact_sources WHERE account_id=%s", (mail["id"],)
        ).fetchone()
        cfg = oauth.decrypt(row["config_cipher"])
        cfg["expires_at"] = time.time() - 1
        db.execute(
            "UPDATE inbox_contact_sources SET config_cipher=%s WHERE account_id=%s",
            (oauth.encrypt(cfg), mail["id"]),
        )
    seen = []
    monkeypatch.setattr(contacts, "page", lambda token, cursor: (seen.append(token) or [], None))
    path = "/api/inbox/accounts/" + mail["id"] + "/contacts"
    response = owner.post(path + "/sync", json={"revision": owner.get(path).json()["revision"]})
    assert response.status_code == 200, response.text
    assert seen == ["synthetic-refreshed-access"] and provider["calls"][-1][1]["scope"] == oauth.CONTACT_SCOPE
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == original
        )


def test_discovered_mail_correspondents_use_current_private_headers_without_creating_contacts(
    monkeypatch, tmp_path, isolated_database
):
    from test_inbox import setup
    from server.inbox_messages import remember_result

    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        remember_result(
            db,
            mail,
            user,
            dict(messages=[dict(uid=1, validity="1", folder="INBOX", sender="Lea <lea@example.test>")]),
        )
    found = owner.get("/api/inbox/contacts/discovered?query=lea").json()["items"]
    assert (
        found[0]["email"] == "lea@example.test" and found[0]["reference_id"] and found[0]["source"] == "mail"
    )
    assert owner.get("/api/inbox/contacts").json()["items"] == []


def test_provider_contacts_normalization_ignores_invalid_records():
    account_id = uuid4()
    rows = contacts.people(
        account_id,
        [
            person("a", "lea@example.test", "Lea"),
            person("a", "lea@example.test", "Lea"),
            person("b", "bad"),
            dict(resourceName="https://evil.example.test/"),
        ],
    )
    assert len(rows) == 1 and next(iter(rows.values()))["name"] == "Lea"


def test_incomplete_contact_consent_cannot_change_mail_or_existing_contact_access(provider):
    owner, user, mail, original = connected(provider)
    before = owner.get("/api/inbox/accounts/" + mail["id"] + "/contacts").json()
    flow = owner.post(
        "/api/inbox/oauth/google/start", json=dict(account_id=mail["id"], purpose="contacts")
    ).json()
    browser = TestClient(app)
    launch = browser.get(flow["launch_url"], follow_redirects=False)
    params = parse_qs(urlsplit(launch.headers["location"]).query)
    provider["nonce"] = params["nonce"][0]
    provider["token_changes"] = {"scope": "openid email"}
    result = finish_callback(browser, params)
    assert "Kontaktzugriff fehlt" in result.text
    assert owner.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert owner.get("/api/inbox/accounts/" + mail["id"] + "/contacts").json() == before
    assert (
        owner.post(
            "/api/inbox/oauth/microsoft/start", json=dict(account_id=mail["id"], purpose="contacts")
        ).status_code
        == 422
    )
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (mail["id"],)
            ).fetchone()["config_cipher"]
            == original
        )


def test_people_request_has_fixed_tls_destination_and_bounded_response(monkeypatch):
    import httpx

    factory = httpx.Client
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"connections": [person("a", "alice@example.test")]})

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return factory(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(contacts.httpx, "Client", client)
    result, cursor = contacts.page("synthetic-contacts-bearer", "https://untrusted.example.test/page")
    assert len(result) == 1 and cursor is None
    assert requests[0].url.host == "people.googleapis.com" and requests[0].url.scheme == "https"
    assert requests[0].headers["Authorization"] == "Bearer synthetic-contacts-bearer"
    assert requests[0].url.params["pageToken"] == "https://untrusted.example.test/page"
    assert "synthetic-contacts-bearer" not in str(requests[0].url)
    monkeypatch.setattr(
        contacts.httpx,
        "Client",
        lambda **kwargs: factory(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, content=b" " * (2 * 1024**2 + 1))
            ),
            **kwargs,
        ),
    )
    with pytest.raises(ValueError, match="budget"):
        contacts.page("synthetic-contacts-bearer", None)
