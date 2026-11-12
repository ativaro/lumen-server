"""Real DB/session/RLS flow with signed synthetic provider identities, no real account."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlsplit
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from server import inbox_oauth as oauth
from server.app import app
from server.db import connection
from server.inbox import credentials
from test_auth import account


@pytest.fixture
def provider(monkeypatch, isolated_database):
    for name in ("GOOGLE", "MICROSOFT"):
        monkeypatch.setenv("LUMEN_INBOX_" + name + "_CLIENT_ID", "synthetic-client")
        monkeypatch.setenv("LUMEN_INBOX_" + name + "_CLIENT_SECRET", "synthetic-client-secret")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "fixture-key"
    state = {"nonce": "", "subject": "synthetic-subject", "calls": [], "changes": {}}

    def request(url, data=None):
        state["calls"].append((url, data))
        if url.endswith(("certs", "keys")):
            return {"keys": [jwk]}
        if data["grant_type"] == "refresh_token":
            return {
                "token_type": "Bearer",
                "access_token": "synthetic-refreshed-access",
                "refresh_token": "synthetic-rotated-refresh",
                "expires_in": 3600,
                **state.get("token_changes", {}),
            }
        google = "googleapis.com" in url
        tid = "00000000-1111-2222-3333-444444444444"
        claims = {
            "iss": "https://accounts.google.com"
            if google
            else "https://login.microsoftonline.com/" + tid + "/v2.0",
            "aud": "synthetic-client",
            "sub": state["subject"],
            "nonce": state["nonce"],
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()),
            "email": "alex@example.test",
            "email_verified": True,
            "preferred_username": "alex@example.test",
            "tid": tid,
            **state["changes"],
        }
        return {
            "token_type": "Bearer",
            "access_token": "synthetic-access",
            "refresh_token": "synthetic-refresh",
            "expires_in": 3600,
            "id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": "fixture-key"}),
            **state.get("token_changes", {}),
        }

    class Provider(BaseHTTPRequestHandler):
        # Native test seam: debug builds send `https://host/path` to `LUMEN_TEST_OAUTH_PROVIDER/host/path`.
        def answer(self, data):
            try:
                body, status = json.dumps(request("https:/" + self.path, data)).encode(), 200
            except Exception:
                body, status = b"{}", 400
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.answer(None)

        def do_POST(self):
            self.answer(dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode())))

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUMEN_TEST_OAUTH_PROVIDER", "http://127.0.0.1:%d" % server.server_address[1])
    # The remaining Python token refresh (mail transport, calendar reader) uses the same provider in-process.
    monkeypatch.setattr(oauth, "provider_json", request)
    yield state
    server.shutdown()
    server.server_close()


def begin(client, state, name="google", account_id=None):
    result = client.post("/api/inbox/oauth/" + name + "/start", json={"account_id": account_id})
    assert result.status_code == 200, result.text
    flow = result.json()
    browser = TestClient(app)
    launched = browser.get(flow["launch_url"], follow_redirects=False)
    assert launched.status_code == 303, launched.text
    params = parse_qs(urlsplit(launched.headers["location"]).query)
    assert params["code_challenge_method"] == ["S256"] and len(params["code_challenge"][0]) == 43
    state["nonce"] = params["nonce"][0]
    return flow, browser, params


def finish_callback(browser, params, name="google"):
    return browser.get(
        "/api/inbox/oauth/callback/" + name,
        params={"state": params["state"][0], "code": "synthetic-single-use-code"}, follow_redirects=False,
    )


@pytest.mark.parametrize("name", ["google", "microsoft"])
def test_provider_account_confirmation_identity_reconnect_and_duplicate(provider, name, tmp_path):
    client, user = account()
    other, _ = account()
    flow, browser, params = begin(client, provider, name)
    url = "/api/inbox/oauth/flows/" + flow["id"]
    assert other.get(url).status_code == 404
    assert (
        client.post(url + "/confirm", json={"title": "Nordlicht", "store_credentials": True}).status_code
        == 409
    )
    assert finish_callback(browser, params, name).status_code == 303
    calls = len(provider["calls"])
    assert finish_callback(browser, params, name).status_code == 200
    assert len(provider["calls"]) == calls
    review = client.get(url).json()
    assert review["state"] == "ready" and review["address"] == "alex@example.test"
    assert "synthetic-access" not in str(review) and "synthetic-refresh" not in str(review)
    assert client.get("/api/inbox/accounts").json() == []
    result = client.post(url + "/confirm", json={"title": "Nordlicht", "store_credentials": True})
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["auth_provider"] == name and saved["revision"] == 1
    assert (
        client.post(url + "/confirm", json={"title": "Nordlicht", "store_credentials": True}).json()["id"]
        == saved["id"]
    )
    assert "synthetic-" not in str(saved)
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (saved["id"],)).fetchone()
        cfg = credentials(row)
        assert cfg["auth_provider"] == name and cfg["password"] == ""
        assert "synthetic-refresh" not in str(db.execute("SELECT * FROM inbox_oauth_tokens").fetchone())
    settings = dict(title="Persönlich", revision=1, preferences={"signature": "Danke!"})
    assert (
        client.patch(
            "/api/inbox/accounts/" + saved["id"] + "/settings",
            json={**settings, "username": "evil@example.test"},
        ).status_code
        == 422
    )
    edited = client.patch("/api/inbox/accounts/" + saved["id"] + "/settings", json=settings)
    assert edited.status_code == 200, edited.text
    # Adding the same provider identity never creates an orphan or silently replaces a connection.
    duplicate, b, p = begin(client, provider, name)
    finish_callback(b, p, name)
    assert (
        client.post(
            "/api/inbox/oauth/flows/" + duplicate["id"] + "/confirm",
            json={"title": "Duplicate", "store_credentials": True},
        ).status_code
        == 409
    )
    reconnect, b, p = begin(client, provider, name, saved["id"])
    finish_callback(b, p, name)
    renewed = client.post(
        "/api/inbox/oauth/flows/" + reconnect["id"] + "/confirm",
        json={"title": "Ignored for existing account", "store_credentials": True},
    )
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["id"] == saved["id"] and renewed.json()["title"] == "Persönlich"
    assert renewed.json()["preferences"]["signature"] == "Danke!" and renewed.json()["revision"] == 3
    assert len(client.get("/api/inbox/accounts").json()) == 1
    with connection(other.get("/api/me").json()["user"]["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_oauth_tokens").fetchone()["n"] == 0
    # The native owner logs neither authorization codes nor provider credentials.
    log = (tmp_path / "rust.log").read_text()
    assert "synthetic-" not in log and "state=" not in log


@pytest.mark.parametrize(
    "changes",
    [
        {"nonce": "wrong"},
        {"iss": "https://evil.invalid"},
        {"aud": "another-client"},
        {"exp": 1},
        {"email_verified": False},
    ],
)
def test_identity_verification_fails_closed(provider, changes):
    client, _ = account()
    flow, browser, params = begin(client, provider)
    provider["changes"] = changes
    response = finish_callback(browser, params)
    assert "synthetic-" not in response.text and "alex@" not in response.text
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert (
        client.post(
            "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
            json={"title": "No", "store_credentials": True},
        ).status_code
        == 409
    )
    assert client.get("/api/inbox/accounts").json() == []


@pytest.mark.parametrize("name,scope", [
    ("google", "openid email"),
    ("google", ""),
    ("google", None),
    ("microsoft", "openid email offline_access https://outlook.office.com/IMAP.AccessAsUser.All"),
])
def test_partial_mail_consent_never_creates_a_connected_account(provider, name, scope):
    client, _ = account()
    flow, browser, params = begin(client, provider, name)
    provider["token_changes"] = {"scope": scope}
    response = finish_callback(browser, params, name)
    assert "Postfachzugriff" in response.text
    assert "synthetic-" not in response.text
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert client.post("/api/inbox/oauth/flows/" + flow["id"] + "/confirm", json={
        "title": "Not connected", "store_credentials": True,
    }).status_code == 409
    assert client.get("/api/inbox/accounts").json() == []


@pytest.mark.parametrize("name", ["google", "microsoft"])
@pytest.mark.parametrize("mail_only", [False, True])
def test_explicit_complete_mail_consent_connects(provider, name, mail_only):
    client, _ = account()
    flow, browser, params = begin(client, provider, name)
    scopes = oauth.PROVIDERS[name]["scope"].split()
    provider["token_changes"] = {"scope": " ".join(s for s in scopes if not mail_only or s.startswith("https://"))}
    finish_callback(browser, params, name)
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "ready"


@pytest.mark.parametrize("name", ["google", "microsoft"])
def test_partial_mail_consent_on_token_refresh_is_rejected(provider, name):
    provider["token_changes"] = {"scope": "openid email"}
    with pytest.raises(oauth.IncompleteMailConsent):
        oauth.token_request(name, {"grant_type": "refresh_token", "refresh_token": "synthetic-refresh"})


def test_flow_expiry_cancel_session_and_client_binding(provider, monkeypatch):
    client, _ = account()
    flow, browser, params = begin(client, provider)
    url = "/api/inbox/oauth/flows/" + flow["id"]
    with connection() as db:
        from server.identity import new_session

        token, _ = new_session(db, client.get("/api/me").json()["user"]["id"])
    another = TestClient(app)
    another.cookies.set("lumen_session", token)
    assert another.get(url).status_code == 404
    assert client.post(url + "/cancel", json={}).status_code == 200
    finish_callback(browser, params)
    assert client.get(url).json()["state"] == "cancelled" and not provider["calls"]
    flow, browser, params = begin(client, provider)
    with connection() as db:
        db.execute(
            "UPDATE inbox_oauth_flows SET expires=now()-interval '1 second' WHERE id=%s", (flow["id"],)
        )
    finish_callback(browser, params)
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).status_code == 410
    flow, browser, params = begin(client, provider)
    monkeypatch.setenv("LUMEN_INBOX_GOOGLE_CLIENT_ID", "another-registration")
    finish_callback(browser, params)
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert not provider["calls"]


def test_refresh_rotation_destination_binding_and_disconnect(provider):
    client, user = account()
    flow, browser, params = begin(client, provider)
    finish_callback(browser, params)
    saved = client.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm", json={"title": "Mail", "store_credentials": True}
    ).json()
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM inbox_oauth_tokens WHERE account_id=%s", (saved["id"],)).fetchone()
        cfg = oauth.decrypt(row["config_cipher"])
        cfg["expires_at"] = 1
        db.execute(
            "UPDATE inbox_oauth_tokens SET config_cipher=%s WHERE account_id=%s",
            (oauth.encrypt(cfg), saved["id"]),
        )
    target = {"host": "imap.gmail.com", "port": 993, "tls": "ssl", "protocol": "imap"}
    with pytest.raises(Exception) as error:
        oauth.access_token(saved["id"], user["id"], "google", {**target, "host": "evil.invalid"})
    assert error.value.status_code == 403
    assert oauth.access_token(saved["id"], user["id"], "google", target) == "synthetic-refreshed-access"
    assert provider["calls"][-1][1]["refresh_token"] == "synthetic-refresh"
    with connection(user["id"]) as db:
        cfg = oauth.decrypt(
            db.execute(
                "SELECT config_cipher FROM inbox_oauth_tokens WHERE account_id=%s", (saved["id"],)
            ).fetchone()["config_cipher"]
        )
        assert cfg["refresh_token"] == "synthetic-rotated-refresh"
    assert client.delete("/api/inbox/accounts/" + saved["id"]).status_code == 200
    with pytest.raises(Exception) as error:
        oauth.access_token(saved["id"], user["id"], "google", target)
    assert error.value.status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM inbox_oauth_tokens").fetchone()["n"] == 0


def test_unconfigured_and_invalid_provider_never_begin(provider, monkeypatch):
    client, _ = account()
    monkeypatch.delenv("LUMEN_INBOX_GOOGLE_CLIENT_SECRET")
    status = client.get("/api/inbox/oauth/providers")
    assert status.status_code == 200 and not status.json()[0]["configured"]
    assert "synthetic-client" not in status.text
    assert client.post("/api/inbox/oauth/google/start", json={}).status_code == 503
    assert client.post("/api/inbox/oauth/evil/start", json={}).status_code == 422
    assert client.get("/api/inbox/oauth/launch/" + uuid4().hex).status_code == 404


def test_microsoft_personal_mailbox_has_its_documented_smtp_server(provider):
    client, user = account()
    tenant = "9188040d-6c67-4c5b-b112-36a304b66dad"
    provider["changes"] = {"tid": tenant, "iss": "https://login.microsoftonline.com/" + tenant + "/v2.0"}
    flow, browser, params = begin(client, provider, "microsoft")
    finish_callback(browser, params, "microsoft")
    response = client.post(
        "/api/inbox/oauth/flows/" + flow["id"] + "/confirm",
        json={"title": "Outlook.com", "store_credentials": True},
    )
    assert response.status_code == 200, response.text
    with connection() as db:
        target = db.execute(
            "SELECT * FROM mail_targets WHERE id=%s", (response.json()["smtp_target"],)
        ).fetchone()
    assert target["host"] == "smtp-mail.outlook.com"
    assert oauth.access_token(response.json()["id"], user["id"], "microsoft", target) == "synthetic-access"


def test_ready_return_is_private_to_starting_session_until_confirmation(provider):
    client,user=account()
    other,_=account()
    flow,browser,params=begin(client,provider)
    callback=browser.get('/api/inbox/oauth/callback/google',params={'state':params['state'][0],'code':'synthetic-code'},follow_redirects=False)
    assert callback.status_code==303
    assert callback.headers['location']=='/?app=inbox&area=accounts&oauth=review'
    assert callback.headers['referrer-policy']=='no-referrer'
    assert callback.headers['cache-control']=='no-store'
    # Neither the provider callback nor opening the landing page authorizes storage.
    assert client.get('/api/inbox/accounts').json()==[]
    ready=client.get('/api/inbox/oauth/ready')
    assert ready.status_code==200 and ready.headers['cache-control']=='no-store'
    assert [(r['id'],r['address'],r['purpose']) for r in ready.json()]==[(flow['id'],'alex@example.test','mail')]
    assert 'synthetic-' not in ready.text
    assert other.get('/api/inbox/oauth/ready').json()==[]
    from server.identity import new_session
    with connection() as db:token,_=new_session(db,user['id'])
    another=TestClient(app);another.cookies.set('lumen_session',token)
    assert another.get('/api/inbox/oauth/ready').json()==[]
    status=client.post('/api/inbox/oauth/flows/'+flow['id']+'/confirm',json={'title':'Postfach','store_credentials':True})
    assert status.status_code==200
    assert client.get('/api/inbox/oauth/ready').json()==[]


def test_native_return_points_back_to_paired_inbox(provider):
    from test_desktop_inbox import connect
    owner,user=account()
    _,app_session=connect(owner,user)
    flow,browser,params=begin(app_session,provider)
    callback=finish_callback(browser,params)
    assert callback.status_code==303 and callback.headers['location']=='/api/inbox/oauth/returned'
    landing=browser.get(callback.headers['location'])
    assert 'Schließe diesen Browser-Tab' in landing.text and 'alex@' not in landing.text
    assert owner.get('/api/inbox/oauth/ready').json()==[]
    result=app_session.get('/api/inbox/oauth/ready')
    assert result.status_code==200 and result.json()[0]['id']==flow['id']
    app_session.post('/api/inbox/oauth/flows/'+flow['id']+'/cancel',json={}).raise_for_status()
    assert app_session.get('/api/inbox/oauth/ready').json()==[]
