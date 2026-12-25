"""The one call of a connected service for Lumen's apps (`rust/src/service_client.rs`), and the rights and the reused
client of its sign-in. A local TLS peer stands in for the service; no provider or account.

`lumen-backend service-call` (debug builds only) does an app's work in a process of its own, as the worker is one."""
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

import native_worker
import service_keys
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_mcp_oauth import ends, setup, stored, wait
from test_rust_mcp_watch import OAuthFixture, peer as peer


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


HEADERS = dict(Authorization="Bearer synthetic-mcp-secret")
READ = dict(tool="read_state", arguments=dict(limit=2))


def connected(peer, **body):
    owner, user = account()
    body = dict(id=str(uuid4()), title="Synthetic", url=peer["origin"] + "/mcp", headers=HEADERS, allow_tools=True) | body
    reply = owner.post("/api/services/mcp", json=body)
    assert reply.status_code == 200, reply.text
    return owner, user, reply.json()


def app(rust_server, user, service, *calls):
    request = json.dumps(dict(user=str(user["id"]), service=str(service), calls=list(calls)))
    done = subprocess.run([str(native_worker.binary()), "service-call"], input=request.encode(), capture_output=True,
                          env=rust_server.rust_env, check=True, timeout=120)
    return json.loads(done.stdout)


def results(rust_server, user, service, *calls):
    reply = app(rust_server, user, service, *calls)
    assert "results" in reply, reply
    return reply["results"]


def test_an_app_calls_tools_by_name_outside_the_api_process(peer, rust_server):
    # Whether runs get the service's own tools is another switch: this connection only serves the app.
    _, user, service = connected(peer, allow_tools=False)
    first, second = results(rust_server, user, service["id"], READ,
                            dict(tool="write_state", arguments=dict(subject="synthetic")))
    assert first == dict(text="Read synthetic state", data=dict(count=2))
    assert second["text"].startswith("Written ") and second["data"] is None
    assert peer["writes"] == [dict(subject="synthetic")]
    # An app knows its tool: no list is fetched for it.
    assert "tools/list" not in peer["methods"] and peer["methods"].count("tools/call") == 2


@pytest.mark.parametrize("sse", [False, True])
def test_an_app_has_room_for_a_mail_with_its_attachments_and_the_model_keeps_its_bounds(peer, rust_server, sse):
    peer["sse"], peer["big"] = sse, "b" * (3 * 1024 * 1024)
    owner, user, service = connected(peer)
    attachment = "a" * (25 * 1024 * 1024 * 4 // 3)
    read, written = results(rust_server, user, service["id"], READ, dict(tool="write_state", arguments=dict(data=attachment)))
    assert read["text"].startswith(peer["big"]), str(read)[:300]
    assert peer["writes"] == [dict(data=attachment)] and written["text"].startswith("Written ")
    # A run of the model reaches the same connection with the model's bounds, as before.
    from test_native_tools import running
    from test_project_collections import create
    project = create(owner)
    owner.put(f"/api/services/mcp/{service['id']}/projects",
              json=dict(revision=service["revision"], project_ids=[project["id"]], allow_tools=True)).raise_for_status()
    task = running(owner, user)
    token = service_keys.service_cipher().encrypt(json.dumps(dict(purpose="remote-mcp", user_id=str(user["id"]), task_id=str(task["id"]), generation=task["generation"], connection_id=service["id"], revision=service["revision"] + 1)).encode()).decode()
    payload = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="write_state", arguments=dict(data="a" * (1024 * 1024))))
    refused = rust_server.post("/api/internal/remote-mcp/" + service["id"],
                               headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}, json=payload)
    assert refused.status_code == 413, refused.text
    assert len(peer["writes"]) == 1


def test_an_app_learns_whether_its_call_may_have_happened(peer, rust_server):
    owner, user, service = connected(peer)
    peer["tool_error"] = "Daily quota exceeded"
    (refused,) = results(rust_server, user, service["id"], READ)
    assert refused == dict(status=422, detail="Daily quota exceeded", unclear=False)
    del peer["tool_error"]
    peer["rpc_error"] = dict(code=-32602, message="Unknown tool: read_state")
    (unknown,) = results(rust_server, user, service["id"], READ)
    assert unknown == dict(status=422, detail="Unknown tool: read_state", unclear=False)
    peer["rpc_error"] = dict(code=-32000, message="Backend busy")
    (open_end,) = results(rust_server, user, service["id"], READ)
    assert open_end == dict(status=502, detail="Backend busy", unclear=True)
    del peer["rpc_error"]
    peer["fail_call"] = True
    (broken,) = results(rust_server, user, service["id"], READ)
    assert broken["status"] == 500 and broken["unclear"] is True
    (wrong,) = results(rust_server, user, service["id"], dict(tool="read_state", arguments=[1]))
    assert wrong["status"] == 422 and wrong["unclear"] is False
    sent = len(peer["methods"])
    other, stranger = account()
    assert app(rust_server, stranger, service["id"], READ)["status"] == 404
    owner.post("/api/services/mcp", json=dict(id=service["id"], revision=service["revision"], title="Synthetic",
                                              enabled=False, allow_tools=True)).raise_for_status()
    assert app(rust_server, user, service["id"], READ)["status"] == 409
    owner.delete("/api/services/" + service["id"]).raise_for_status()
    assert app(rust_server, user, service["id"], READ)["status"] == 404
    assert len(peer["methods"]) == sent


def signed_in(peer):
    """An OAuth connection with an expired token and a saved client, as a sign-in left it."""
    owner, user, service = connected(peer, headers={}, oauth=True)
    store = OAuthFixture(service["id"], user, service["revision"])
    store.write(dict(tokens=dict(access_token="expired", token_type="Bearer", refresh_token="synthetic-refresh"),
                     expires_at=time.time() - 1, client=dict(client_id="synthetic-client", token_endpoint_auth_method="none"),
                     metadata=dict(token_endpoint=peer["origin"] + "/token")))
    return user, service, store


def test_the_api_and_the_worker_may_renew_the_same_sign_in_at_once(peer, rust_server):
    user, service, store = signed_in(peer)
    peer["refresh_barrier"] = threading.Barrier(2)
    # What a signed-in service sends may well name its own address.
    peer["big"] = "Connect " + peer["origin"] + "/mcp to Lumen."
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: app(rust_server, user, service["id"], READ), range(2)))
    assert [reply["results"][0]["text"].split("\n")[0] for reply in replies] == [peer["big"]] * 2, replies
    assert peer["refreshes"] == 2 and store.read()["tokens"]["access_token"] == "synthetic-mcp-secret"


OWN = dict(id="own-client.apps.example", secret="own/secret+value")


def sign_in(peer, rust_server, owner, identity, **body):
    """One sign-in with a client of her own, up to „ready“; answers what the authorize address asked for."""
    path = "/api/services/mcp/" + identity + "/oauth"
    reply = rust_server.post(path, headers=auth(owner), json=body)
    assert reply.status_code == 200, reply.text
    values = parse_qs(urlsplit(wait(rust_server, owner, identity, "waiting")["url"]).query)
    peer["challenge"] = values["code_challenge"][0]
    params = dict(code="synthetic-code", state=values["state"][0], iss=peer["origin"])
    rust_server.get("/api/services/mcp/oauth/callback", headers=auth(owner), params=params).raise_for_status()
    ends(rust_server, owner, identity, "ready")
    return values


def test_a_connection_asks_only_for_the_rights_it_needs_and_she_may_take_some_away(peer, rust_server):
    peer["own"], peer["scopes"] = OWN, ["read", "send", "delete"]
    owner, user, identity = setup(peer)
    path = "/api/services/mcp/" + identity + "/oauth"
    post = lambda **body: rust_server.post(path, headers=auth(owner), **body)
    listed = lambda: rust_server.get("/api/services/mcp", headers=auth(owner)).json()[0]
    typed = dict(client_id=OWN["id"], client_secret=OWN["secret"])
    post().raise_for_status()
    required = ends(rust_server, owner, identity, "client_required")
    assert required["scopes"] == ["read", "send", "delete"] and required["chosen"] is None and "reuse" not in required
    assert post(json=typed | dict(scopes=[])).status_code == 422
    assert post(json=typed | dict(scopes=["two words"])).status_code == 422
    # A right nobody offers is not asked for, and nothing of a choice is not „everything“.
    post(json=typed | dict(scopes=["admin"])).raise_for_status()
    ends(rust_server, owner, identity, "failed")
    values = sign_in(peer, rust_server, owner, identity, **typed, scopes=["read", "send", "admin"])
    assert values["scope"] == ["read send"]
    assert listed()["oauth_scopes"] == ["read", "send", "delete"] and listed()["oauth_chosen"] == ["read", "send"]
    assert stored(user, identity)[1]["oauth_data"]["chosen"] == ["read", "send"]
    # A new name leaves sign-in and choice alone.
    save = lambda **body: owner.post("/api/services/mcp", json=dict(id=identity, revision=listed()["revision"], title="Renamed", allow_tools=True) | body)
    save().raise_for_status()
    assert listed()["oauth_ready"] and listed()["oauth_chosen"] == ["read", "send"]
    # The connection says what it needs: other rights, another sign-in, with the client that stays.
    save(scopes=["read"]).raise_for_status()
    assert not listed()["oauth_ready"] and listed()["scopes"] == ["read"] and listed()["oauth_scopes"] == ["read"]
    assert sign_in(peer, rust_server, owner, identity)["scope"] == ["read"]
    # All boxes ticked again is no choice of her own.
    assert sign_in(peer, rust_server, owner, identity, **typed, scopes=["read"])["scope"] == ["read"]
    assert "chosen" not in stored(user, identity)[1]["oauth_data"]
    save(scopes=[]).raise_for_status()
    assert listed()["scopes"] is None and listed()["oauth_scopes"] == ["read", "send", "delete"]


def test_her_client_serves_a_further_connection_at_the_same_sign_in(peer, rust_server):
    peer["own"] = OWN
    owner, user, first = setup(peer)
    second = str(uuid4())
    owner.post("/api/services/mcp", json=dict(id=second, title="Second", url=peer["origin"] + "/mcp/second", oauth=True,
                                              allow_tools=True)).raise_for_status()
    path = lambda identity: "/api/services/mcp/" + identity + "/oauth"
    post = lambda identity, **body: rust_server.post(path(identity), headers=auth(owner), **body)
    sign_in(peer, rust_server, owner, first, client_id=OWN["id"], client_secret=OWN["secret"])
    post(second).raise_for_status()
    required = ends(rust_server, owner, second, "client_required")
    assert required["reuse"] == [dict(id=first, title="Native OAuth")] and required["issuer"] == peer["origin"]
    assert post(second, json=dict(reuse=first, client_id="other")).status_code == 422
    assert post(second, json=dict(reuse=str(uuid4()))).status_code == 404
    values = sign_in(peer, rust_server, owner, second, reuse=first)
    # Consent is asked again, so that a client consented to before still gets a renewal token.
    assert values["client_id"] == [OWN["id"]] and values["prompt"] == ["consent"]
    assert stored(user, second)[1]["oauth_data"]["client"] == stored(user, first)[1]["oauth_data"]["client"]
    seen = json.dumps(required) + rust_server.get("/api/services/mcp", headers=auth(owner)).text
    assert OWN["secret"] not in seen
    # Removing the first leaves the second as it was: it still renews.
    owner.delete("/api/services/" + first).raise_for_status()
    row, cfg = stored(user, second)
    cfg["oauth_data"]["expires_at"] = 0
    with connection(user["id"]) as db:
        db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s",
                   (service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), second))
    post(second).raise_for_status()
    ends(rust_server, owner, second, "ready")
    assert peer["refreshes"] == 1


def test_her_client_is_sent_nowhere_but_to_the_sign_in_it_was_made_at(peer, rust_server):
    peer["own"] = OWN
    owner, user, first = setup(peer)
    second = str(uuid4())
    owner.post("/api/services/mcp", json=dict(id=second, title="Second", url=peer["origin"] + "/mcp/second", oauth=True,
                                              allow_tools=True)).raise_for_status()
    path = "/api/services/mcp/" + second + "/oauth"
    sign_in(peer, rust_server, owner, first, client_id=OWN["id"], client_secret=OWN["secret"])
    row, cfg = stored(user, first)
    cfg["oauth_data"]["client"]["issuer"] = "https://elsewhere.invalid"
    with connection(user["id"]) as db:
        db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s",
                   (service_keys.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), first))
    exchanges = peer["code_exchanges"]
    rust_server.post(path, headers=auth(owner)).raise_for_status()
    assert "reuse" not in ends(rust_server, owner, second, "client_required")
    rust_server.post(path, headers=auth(owner), json=dict(reuse=first)).raise_for_status()
    ends(rust_server, owner, second, "failed")
    assert peer["code_exchanges"] == exchanges and peer.get("refused", 0) == 0
    # Another person's connection is no client to take.
    stranger, _ = account()
    third = str(uuid4())
    stranger.post("/api/services/mcp", json=dict(id=third, title="Third", url=peer["origin"] + "/mcp", oauth=True,
                                                 allow_tools=True)).raise_for_status()
    refused = rust_server.post("/api/services/mcp/" + third + "/oauth", headers=auth(stranger), json=dict(reuse=first))
    assert refused.status_code == 404, refused.text
