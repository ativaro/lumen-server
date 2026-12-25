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

from gateway_app import app
from database import connection
from service_keys import service_config as credentials
from test_auth import account


@pytest.fixture
def provider(monkeypatch, isolated_database):
    monkeypatch.setenv("LUMEN_INBOX_MICROSOFT_CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("LUMEN_INBOX_MICROSOFT_CLIENT_SECRET", "synthetic-client-secret")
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
        tid = "00000000-1111-2222-3333-444444444444"
        claims = {
            "iss": "https://login.microsoftonline.com/" + tid + "/v2.0",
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
                body, status = request("https:/" + self.path, data), 200
                # What the provider answers a renewal with instead: (status, body).
                if data and data.get("grant_type") == "refresh_token" and state.get("refused"):
                    status, body = state["refused"]
            except Exception:
                body, status = {}, 400
            body = json.dumps(body).encode()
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
    yield state
    server.shutdown()
    server.server_close()


def begin(client, state, name="microsoft", account_id=None):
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


def finish_callback(browser, params, name="microsoft"):
    return browser.get(
        "/api/inbox/oauth/callback/" + name,
        params={"state": params["state"][0], "code": "synthetic-single-use-code"}, follow_redirects=False,
    )


# Restored after the R26 cleanup: these tests exercise the native owner.

@pytest.mark.parametrize(
    "changes",
    [
        {"nonce": "wrong"},
        {"iss": "https://evil.invalid"},
        {"aud": "another-client"},
        {"exp": 1},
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
    ("microsoft", "openid email"),
    ("microsoft", ""),
    ("microsoft", None),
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



def test_flow_expiry_cancel_session_and_client_binding(provider, monkeypatch):
    client, _ = account()
    flow, browser, params = begin(client, provider)
    url = "/api/inbox/oauth/flows/" + flow["id"]
    with connection() as db:
        from accounts import new_session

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
    monkeypatch.setenv("LUMEN_INBOX_MICROSOFT_CLIENT_ID", "another-registration")
    finish_callback(browser, params)
    assert client.get("/api/inbox/oauth/flows/" + flow["id"]).json()["state"] == "failed"
    assert not provider["calls"]



def test_unconfigured_and_invalid_provider_never_begin(provider, monkeypatch):
    client, _ = account()
    monkeypatch.delenv("LUMEN_INBOX_MICROSOFT_CLIENT_SECRET")
    status = client.get("/api/inbox/oauth/providers")
    assert status.status_code == 200 and not status.json()[0]["configured"]
    # Lumen has no Google sign-in of its own.
    assert [row["id"] for row in status.json()] == ["microsoft"]
    assert "synthetic-client" not in status.text
    assert client.post("/api/inbox/oauth/microsoft/start", json={}).status_code == 503
    assert client.post("/api/inbox/oauth/google/start", json={}).status_code == 422
    assert client.post("/api/inbox/oauth/evil/start", json={}).status_code == 422
    assert client.get("/api/inbox/oauth/launch/" + uuid4().hex).status_code == 404



def test_ready_return_is_private_to_starting_session_until_confirmation(provider):
    client,user=account()
    other,_=account()
    flow,browser,params=begin(client,provider)
    callback=browser.get('/api/inbox/oauth/callback/microsoft',params={'state':params['state'][0],'code':'synthetic-code'},follow_redirects=False)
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
    from accounts import new_session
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
