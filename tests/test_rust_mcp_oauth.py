"""Interactive native OAuth over a local TLS peer; no provider accounts or secrets."""

import json
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_mcp_watch import peer as peer
from server import service_access
from server.db import connection


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


def setup(peer):
    peer["oauth"] = True
    owner, user = account()
    identity = str(uuid4())
    reply = owner.post(
        "/api/services/mcp",
        json=dict(
            id=identity, title="Native OAuth", url=peer["origin"] + "/mcp", oauth=True, allow_tools=True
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


def test_native_pkce_callback_persistence_and_current_session(peer, rust_server):
    owner, user, identity = setup(peer)
    start = rust_server.post("/api/services/mcp/" + identity + "/oauth", headers=auth(owner))
    assert start.status_code == 200, start.text
    flow = wait(rust_server, owner, identity, "waiting")
    values = parse_qs(urlsplit(flow["url"]).query)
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
    cfg = service_access.config(row)
    assert cfg["oauth_data"]["client"]["issuer"] == peer["origin"]
    assert cfg["oauth_data"]["tokens"]["access_token"] == "synthetic-mcp-secret"
    assert cfg["oauth_data"]["tokens"]["refresh_token"] == "synthetic-refresh"
    assert cfg["oauth_data"]["tokens"]["scope"] == "read offline_access"
    assert "synthetic-mcp-secret" not in row["config_cipher"]
    listed = rust_server.get("/api/services/mcp", headers=auth(owner))
    assert listed.json()[0]["oauth_ready"]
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
