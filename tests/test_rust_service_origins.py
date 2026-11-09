"""Native origin policy administration uses current sessions and the shared target policy."""
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]
PATH = "/api/services/origins"


def administrator():
    owner, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    return owner, user


def test_native_origin_lists_keep_service_and_provider_policies_separate(peer, rust_server):
    owner, user = account()
    service, provider = "https://" + uuid4().hex + ".test", "https://" + uuid4().hex + ".test"
    with connection() as db:
        for origin, purpose in ((service, "service"), (provider, "provider")):
            db.execute("INSERT INTO service_origins(origin,purpose,approved_by) VALUES(%s,%s,%s)", (origin, purpose, user["id"]))
    for purpose, present, absent in (("service", service, provider), ("provider", provider, service)):
        response = rust_server.get(PATH, params={"purpose": purpose}, headers=auth(owner))
        assert response.status_code == 200, response.text
        rows = response.json()
        assert rows == sorted(rows, key=lambda row: row["origin"])
        assert {"origin": present, "host_managed": False} in rows
        assert absent not in {row["origin"] for row in rows}
    assert {"origin": peer["origin"], "host_managed": True} in rust_server.get(PATH, headers=auth(owner)).json()
    assert rust_server.get(PATH, params={"purpose": "unknown"}, headers=auth(owner)).status_code == 422


def test_native_origin_admin_add_remove_and_host_policy(peer, rust_server):
    owner, user = account()
    target = "https://" + urlsplit(peer["origin"]).hostname
    body = {"origin": target}
    assert rust_server.post(PATH, headers=auth(owner), json=body).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert rust_server.post(PATH, headers=auth(owner), json=body).status_code == 200
    assert {"origin": target, "host_managed": False} in rust_server.get(PATH, headers=auth(owner)).json()
    assert rust_server.request("DELETE", PATH, headers=auth(owner), json=body).status_code == 200
    assert target not in {row["origin"] for row in rust_server.get(PATH, headers=auth(owner)).json()}
    assert rust_server.request("DELETE", PATH, headers=auth(owner), json={"origin": peer["origin"]}).status_code == 409
    assert not peer.get("metadata_requests")


@pytest.mark.parametrize("origin", ["http://unapproved.test", "https://user:secret@unapproved.test", "https://unapproved.test/path", "https://unapproved.test:999999", "https://127.0.0.1", "https://169.254.169.254"])
def test_native_origin_rejects_unsafe_targets_without_saving(peer, rust_server, origin):
    owner, _ = administrator()
    response = rust_server.post(PATH, headers=auth(owner), json={"origin": origin})
    assert response.status_code == 400, response.text
    assert "secret" not in response.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_origins WHERE origin=%s", (origin,)).fetchone()


def test_native_origin_plaintext_is_explicit_and_service_only(peer, rust_server):
    owner, user = administrator()
    target = peer["origin"].replace("https://", "http://")
    assert rust_server.post(PATH, headers=auth(owner), json={"origin": target}).status_code == 400
    assert rust_server.post(PATH, headers=auth(owner), json={"origin": target, "allow_plaintext": True}).status_code == 200
    assert rust_server.post(PATH, headers=auth(owner), json={"origin": target, "allow_plaintext": True, "purpose": "provider"}).status_code == 400
    headers = auth(owner)
    headers.pop("X-Lumen-CSRF", None)
    assert rust_server.request("DELETE", PATH, headers=headers, json={"origin": target}).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
    assert rust_server.request("DELETE", PATH, headers=auth(owner), json={"origin": target}).status_code == 403


def test_native_origin_mobile_list_needs_services_and_cannot_inherit_admin(peer, rust_server):
    from code_fixtures import credential, grant_native
    owner, user = administrator()
    mobile, profile, _ = credential((owner, user), "mobile", ["services"])
    assert rust_server.get(PATH, headers=auth(mobile)).status_code == 200
    assert rust_server.post(PATH, headers=auth(mobile), json={"origin": peer["origin"]}).status_code == 403
    grant_native(owner, profile["device_id"], [])
    assert rust_server.get(PATH, headers=auth(mobile)).status_code == 403


def test_native_origin_revocation_blocks_an_existing_service(peer, monkeypatch, request):
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "")
    api = request.getfixturevalue("rust_server")
    owner, _ = administrator()
    assert api.post(PATH, headers=auth(owner), json={"origin": peer["origin"]}).status_code == 200
    config = {"id": str(uuid4()), "title": "Selected local TLS target", "origin": peer["origin"],
              "token_secret": "synthetic-mcp-secret", "always_on": True,
              "operations": [{"id": "status", "title": "Read", "path": "/api/item/1"}]}
    assert api.post("/api/services", headers=auth(owner), json=config).status_code == 200
    assert api.request("DELETE", PATH, headers=auth(owner), json={"origin": peer["origin"]}).status_code == 200
    response = api.post("/api/services/" + config["id"] + "/calls", headers=auth(owner), json={"id": str(uuid4()), "operation": "status"})
    assert response.status_code == 403, response.text
    assert not peer.get("metadata_requests")
