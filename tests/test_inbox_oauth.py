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

from server import inbox_oauth as oauth  # MANUAL
from gateway_app import app
from database import connection
from service_keys import service_config as credentials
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






















