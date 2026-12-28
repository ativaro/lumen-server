"""Interactive native OAuth over a local TLS peer; no provider accounts or secrets."""

import json
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import service_keys
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_mcp_watch import peer as peer
from database import connection


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def setup(peer, allow_tools=True):
    peer["oauth"] = True
    owner, user = account()
    identity = str(uuid4())
    reply = owner.post(
        "/api/services/mcp",
        json=dict(
            id=identity, title="Native OAuth", url=peer["origin"] + "/mcp", oauth=True, allow_tools=allow_tools
        ),
    )
    reply.raise_for_status()
    return owner, user, identity


def wait(rust_server, owner, identity, state):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        value = rust_server.get("/api/services/mcp/" + identity + "/oauth", headers=auth(owner))
        value.raise_for_status()
        if value.json()["status"] == state:
            return value.json()
        assert value.json()["status"] not in ("failed", "cancelled"), value.json()
        time.sleep(0.02)
    pytest.fail("Native OAuth did not reach " + state)


# A connection without the switch (only the apps use it) signs in the same way.
@pytest.mark.parametrize("allow_tools", [True, False])
def test_native_pkce_callback_persistence_and_current_session(peer, rust_server, allow_tools):
    owner, user, identity = setup(peer, allow_tools)
    start = rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner))
    assert start.status_code == 200, start.text
    flow = wait(rust_server, owner, identity, "waiting")
    values = parse_qs(urlsplit(flow["url"]).query)
    # A service that signs Lumen up by itself sees nothing of the own-client path.
    assert "access_type" not in values and "redirect" not in flow
    # Without a mailbox over the connection there is no account to name.
    assert "login_hint" not in values
    assert values["code_challenge_method"] == ["S256"] and values["scope"] == ["read offline_access"]
    assert values["resource"] == [peer["origin"] + "/mcp"]
    peer["challenge"] = values["code_challenge"][0]
    url = "/api/services/mcp/oauth/callback"
    params = dict(code="synthetic-code", state=values["state"][0], iss=peer["origin"])
    assert rust_server.get(url, headers=auth(owner), params={**params, "state": "wrong"}).status_code == 410
    other, _ = account()
    assert rust_server.get(url, headers=auth(other), params=params).status_code == 403
    assert rust_server.get(
        url, headers=auth(owner), params={**params, "iss": "https://wrong.invalid"}
    ).status_code in (403, 409)
    assert peer.get("code_exchanges", 0) == 0
    result = rust_server.get(url, headers=auth(owner), params=params)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    assert "synthetic-code" not in result.text
    wait(rust_server, owner, identity, "ready")
    assert rust_server.get(url, headers=auth(owner), params=params).status_code == 410
    assert peer["code_exchanges"] == 1 and peer["registrations"] == 1
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM service_access WHERE id=%s", (identity,)).fetchone()
    cfg = service_keys.service_config(row)
    assert cfg["oauth_data"]["client"]["issuer"] == peer["origin"]
    assert cfg["oauth_data"]["tokens"]["access_token"] == "synthetic-mcp-secret"
    assert cfg["oauth_data"]["tokens"]["refresh_token"] == "synthetic-refresh"
    assert cfg["oauth_data"]["tokens"]["scope"] == "read offline_access"
    assert "synthetic-mcp-secret" not in row["config_cipher"]
    listed = rust_server.get("/api/services/mcp", headers=auth(owner))
    assert listed.json()[0]["oauth_ready"] and "oauth_own" not in listed.json()[0]
    assert "synthetic-mcp-secret" not in listed.text
    # A valid saved token should not trigger another registration or consent exchange.
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    wait(rust_server, owner, identity, "ready")
    assert peer["registrations"] == peer["code_exchanges"] == 1


@pytest.mark.parametrize("loss", ["logout", "session_expiry", "revision", "replacement"])
def test_native_callback_cannot_complete_with_replaced_authority(peer, rust_server, loss):
    owner, user, identity = setup(peer)
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    flow = wait(rust_server, owner, identity, "waiting")
    values = parse_qs(urlsplit(flow["url"]).query)
    peer["challenge"] = values["code_challenge"][0]
    headers = auth(owner)
    if loss == "logout":
        owner.post("/api/auth/logout").raise_for_status()
    elif loss == "session_expiry":
        with connection() as db:
            db.execute(
                "UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE user_id=%s",
                (user["id"],),
            )
    elif loss == "revision":
        owner.post(
            "/api/services/mcp",
            json=dict(id=identity, revision=1, title="Changed", allow_tools=True, enabled=False),
        ).raise_for_status()
    else:
        rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=headers).raise_for_status()
    result = rust_server.get(
        "/api/services/mcp/oauth/callback",
        headers=headers,
        params=dict(code="synthetic-code", state=values["state"][0], iss=peer["origin"]),
    )
    assert result.status_code in (401, 409, 410), result.text
    assert peer.get("code_exchanges", 0) == 0


def test_bad_metadata_issuer_never_gets_a_registration_or_token(peer, rust_server):
    owner, _, identity = setup(peer)
    peer["wrong_issuer"] = True
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    end = time.monotonic() + 8
    while time.monotonic() < end:
        value = rust_server.get("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).json()
        if value["status"] == "failed":
            break
        time.sleep(0.02)
    assert value == {"status": "failed", "url": None}
    assert peer.get("registrations", 0) == peer.get("code_exchanges", 0) == 0
    assert "synthetic" not in json.dumps(value)


@pytest.mark.parametrize("decline", [False, True])
def test_failed_or_declined_code_keeps_existing_encrypted_configuration(peer, rust_server, decline):
    owner, user, identity = setup(peer)
    with connection(user["id"]) as db:
        before = db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (identity,)).fetchone()[
            "config_cipher"
        ]
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    flow = wait(rust_server, owner, identity, "waiting")
    values = parse_qs(urlsplit(flow["url"]).query)
    peer["challenge"] = values["code_challenge"][0]
    peer["reject_code"] = True
    params = dict(state=values["state"][0], iss=peer["origin"])
    params.update({"error": "access_denied"} if decline else {"code": "synthetic-code"})
    result = rust_server.get("/api/services/mcp/oauth/callback", headers=auth(owner), params=params)
    assert result.status_code == 200, result.text
    wanted = "cancelled" if decline else "failed"
    end = time.monotonic() + 8
    while time.monotonic() < end:
        status = rust_server.get("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).json()
        if status["status"] == wanted:
            break
        time.sleep(0.02)
    assert status == {"status": wanted, "url": None}
    with connection(user["id"]) as db:
        after = db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (identity,)).fetchone()[
            "config_cipher"
        ]
    assert after == before
    assert peer.get("code_exchanges", 0) == (0 if decline else 1)


CALLBACK = "http://testserver/api/services/mcp/oauth/callback"


def ends(rust_server, owner, identity, state):
    end = time.monotonic() + 8
    while time.monotonic() < end:
        value = rust_server.get("/api/services/mcp/" + identity + "/oauth", headers=auth(owner))
        value.raise_for_status()
        if value.json()["status"] == state:
            return value.json()
        time.sleep(0.02)
    pytest.fail("Native OAuth did not end as " + state + ": " + value.text)


def stored(user, identity):
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM service_access WHERE id=%s", (identity,)).fetchone()
    return row, service_keys.service_config(row)


def approve(rust_server, owner, peer, identity):
    """The person says yes at the service: the started sign-in comes back."""
    asked = parse_qs(urlsplit(wait(rust_server, owner, identity, "waiting")["url"]).query)
    peer["challenge"] = asked["code_challenge"][0]
    params = dict(code="synthetic-code", state=asked["state"][0], iss=peer["origin"])
    rust_server.get("/api/services/mcp/oauth/callback", headers=auth(owner), params=params).raise_for_status()
    wait(rust_server, owner, identity, "ready")


def expire(user, identity):
    cfg = stored(user, identity)[1]
    cfg["oauth_data"]["expires_at"] = 0
    with connection(user["id"]) as db:
        db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s",
                   (service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), identity))


@pytest.mark.parametrize("manual", [False, True])
def test_sign_in_after_main_address_change(peer, rust_server, manual):
    owner, user, identity = setup(peer)
    path = "/api/services/mcp/" + identity + "/oauth"
    details = {}
    if manual:
        own = peer["own"] = dict(id="own-client.apps.example", secret="own-secret")
        details = dict(client_id=own["id"], client_secret=own["secret"])
    rust_server.post(path, headers=auth(owner), json=details).raise_for_status()
    approve(rust_server, owner, peer, identity)
    row, cfg = stored(user, identity)
    # Exercise both a required sign-in and an explicit sign-in while the old token still works.
    if peer["mode"] == "handshake":
        from test_rust_mcp_watch import OAuthFixture
        cfg["oauth_data"].pop("tokens")
        OAuthFixture(identity, user, row["revision"]).write(cfg["oauth_data"])
    main = "https://main.invalid"
    with connection() as db:
        db.execute("INSERT INTO server_addresses(address,main) VALUES (%s,true)", (main,))
    callback = "/api/services/mcp/oauth/callback"
    peer["callback"] = main + callback
    headers = {**auth(owner), "Host": "main.invalid", "Origin": main}
    rust_server.post(path, headers=headers).raise_for_status()
    flow = wait(rust_server, owner, identity, "waiting")
    values = parse_qs(urlsplit(flow["url"]).query)
    assert values["redirect_uri"] == [peer["callback"]]
    if manual:
        assert values["client_id"] == [own["id"]] and flow["redirect"] == peer["callback"]
    assert peer.get("registrations", 0) == (0 if manual else 2)
    assert stored(user, identity)[1]["oauth_data"]["client"]["redirect_uris"] == [CALLBACK]
    peer["challenge"] = values["code_challenge"][0]
    params = dict(code="synthetic-code", state=values["state"][0], iss=peer["origin"])
    rust_server.get(callback, headers=headers, params=params).raise_for_status()
    wait(rust_server, owner, identity, "ready")
    client = stored(user, identity)[1]["oauth_data"]["client"]
    assert client["redirect_uris"] == [peer["callback"]] and bool(client.get("own")) == manual
    assert peer["code_exchanges"] == 2


def test_token_requests_ask_for_json(peer, rust_server):
    """GitHub's token endpoint answers as form data unless the request accepts JSON, on renewal too."""
    peer["form_unless_asked"] = True
    owner, user, identity = setup(peer)
    path = "/api/services/mcp/" + identity + "/oauth"
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    approve(rust_server, owner, peer, identity)
    expire(user, identity)
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    wait(rust_server, owner, identity, "ready")
    assert peer["refreshes"] == 1 and peer["code_exchanges"] == 1


def test_a_described_sign_in_without_sign_up_is_not_guessed(peer, rust_server):
    """The service describes its sign-in and names no place to sign up: nothing is sent to a guessed one, whose
    error would end the guide before it starts."""
    owner, _, identity = setup(peer)
    peer["own"] = dict(id="unused", secret="unused")
    peer["register_status"] = 500
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    assert ends(rust_server, owner, identity, "client_required")["redirect"] == CALLBACK
    assert peer.get("registrations", 0) == 0


def test_a_service_without_any_description_is_still_signed_up_at_the_usual_address(peer, rust_server):
    owner, _, identity = setup(peer)
    peer["gate"] = lambda headers: (404, {})
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    assert urlsplit(wait(rust_server, owner, identity, "waiting")["url"]).path == "/authorize"
    assert peer["registrations"] == 1


def test_an_own_client_posts_its_secret_where_the_service_is_silent_about_it(peer, rust_server):
    """A service that lists no way of signing in takes the client the entry names (RFC 8414 would be basic)."""
    owner, user, identity = setup(peer)
    own = peer["own"] = dict(id="own-client.apps.example", secret="own-secret", post=True)
    path = "/api/services/mcp/" + identity + "/oauth"
    start = dict(client_id=own["id"], client_secret=own["secret"], token_auth="client_secret_post")
    rust_server.post(path, headers=auth(owner), json=start).raise_for_status()
    approve(rust_server, owner, peer, identity)
    assert stored(user, identity)[1]["oauth_data"]["client"]["token_endpoint_auth_method"] == "client_secret_post"
    expire(user, identity)
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    wait(rust_server, owner, identity, "ready")
    assert peer["refreshes"] == 1
    assert rust_server.post(path, headers=auth(owner), json=dict(start, token_auth="none")).status_code == 422


def test_own_client_for_a_service_without_sign_up(peer, rust_server):
    owner, user, identity = setup(peer)
    own = peer["own"] = dict(id="own-client.apps.example", secret="own/secret+value")
    path = "/api/services/mcp/" + identity + "/oauth"
    post = lambda **body: rust_server.post(path, headers=auth(owner), **body)
    seen = []

    def sign_in(secret):
        assert post(json=dict(client_id=f" {own['id']} ", client_secret=secret)).status_code == 200
        flow = wait(rust_server, owner, identity, "waiting")
        # The fields stay reachable while the service shows a page of its own.
        assert flow["redirect"] == CALLBACK
        values = parse_qs(urlsplit(flow["url"]).query)
        assert values["client_id"] == [own["id"]] and values["redirect_uri"] == [CALLBACK]
        # Without these a service that issues renewal tokens only on request would end the sign-in within an hour.
        assert values["access_type"] == ["offline"] and values["prompt"] == ["consent"]
        assert values["scope"] == ["read"] and "client_secret" not in values
        peer["challenge"] = values["code_challenge"][0]
        params = dict(code="synthetic-code", state=values["state"][0], iss=peer["origin"])
        seen.append(rust_server.get("/api/services/mcp/oauth/callback", headers=auth(owner), params=params).text)

    post().raise_for_status()
    assert ends(rust_server, owner, identity, "client_required") == dict(
        status="client_required", url=None, redirect=CALLBACK, scopes=["read"], chosen=None
    )
    before = stored(user, identity)[0]["config_cipher"]

    sign_in("wrong-secret")
    assert ends(rust_server, owner, identity, "failed") == dict(
        status="failed", url=None, redirect=CALLBACK, scopes=["read"], chosen=None
    )
    assert peer["refused"] == 1 and stored(user, identity)[0]["config_cipher"] == before

    sign_in(own["secret"])
    seen.append(json.dumps(ends(rust_server, owner, identity, "ready")))
    row, cfg = stored(user, identity)
    client = cfg["oauth_data"]["client"]
    assert client["client_secret"] == own["secret"] and client["own"] is True
    assert client["token_endpoint_auth_method"] == "client_secret_basic" and client["issuer"] == peer["origin"]
    assert cfg["oauth_data"]["tokens"]["refresh_token"] == "synthetic-refresh"
    listed = rust_server.get("/api/services/mcp", headers=auth(owner))
    entry = listed.json()[0]
    assert entry["oauth_ready"] and entry["oauth_own"] and entry["oauth_redirect"] == CALLBACK
    seen += [listed.text, row["config_cipher"]]

    # An expired token is renewed with the saved identifier and secret, without a new consent.
    cfg["oauth_data"]["expires_at"] = 0
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE service_access SET config_cipher=%s WHERE id=%s",
            (service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), identity),
        )
    post().raise_for_status()
    ends(rust_server, owner, identity, "ready")
    assert peer["refreshes"] == 1 and peer["code_exchanges"] == 1
    assert stored(user, identity)[1]["oauth_data"]["client"] == client

    assert all(own["secret"] not in text and "wrong-secret" not in text for text in seen)
    owner.delete("/api/services/" + identity).raise_for_status()
    row, cfg = stored(user, identity)
    assert row["revoked"] and cfg["oauth_data"] == {}
    assert own["secret"] not in json.dumps(cfg) and "synthetic" not in json.dumps(cfg["oauth_data"])


def test_an_open_handshake_without_protected_resource_metadata_stays_refused(peer, rust_server):
    owner, _, identity = setup(peer)
    peer["own"] = dict(id="unused", secret="unused")
    peer["gate"] = lambda headers: (404, {})
    rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner)).raise_for_status()
    assert ends(rust_server, owner, identity, "failed") == dict(status="failed", url=None)
    assert peer.get("registrations", 0) == 0


@pytest.mark.parametrize('failure',['resource','authorization','both','unavailable'])
def test_discovery_uses_verified_alternative_but_never_downgrades_an_outage(peer,rust_server,failure):
    peer['discovery_failure']=failure
    owner,_,identity=setup(peer)
    rust_server.post('/api/services/mcp/'+identity+'/oauth',headers=auth(owner)).raise_for_status()
    if failure=='unavailable':
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            value=rust_server.get('/api/services/mcp/'+identity+'/oauth',headers=auth(owner)).json()
            if value['status']=='failed':
                break
            time.sleep(.02)
        assert value['status']=='failed',value
        assert peer.get('registrations',0)==peer.get('code_exchanges',0)==0
    else:
        value=wait(rust_server,owner,identity,'waiting')
        assert urlsplit(value['url']).path=='/authorize'
        assert peer['registrations']==1
        if failure in ('resource','both'):
            assert '/.well-known/oauth-protected-resource/mcp' in peer['metadata_requests']
        if failure in ('authorization','both'):
            assert '/.well-known/openid-configuration' in peer['metadata_requests']
