"""A token in a header of the person's choice, with the text a service wants in front of it."""
import base64
import json
from uuid import uuid4

import pytest

from database import connection
import service_keys
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]

SECRET = "0f9c1c57-synthetic-token"
LEAD = "PVEAPIToken=reader@pam!lumen="


def gate(header, value):
    """A service that answers only to exactly this header and echoes what it got."""
    def answer(headers):
        sent = headers.get(header)
        if sent != value:
            return 401, {"error": "unauthorized"}
        return 200, {"ok": True, "raw": sent, "encoded": base64.b64encode(sent.encode()).decode()}
    return answer


def save(rust_server, owner, origin, **fields):
    body = {"id": str(uuid4()), "title": "Header test", "origin": origin, "token_secret": SECRET, "always_on": True,
            "operations": [{"id": "status", "title": "Status", "path": "/api/status"}], **fields}
    return body, rust_server.post("/api/services", headers=auth(owner), json=body)


def read(rust_server, owner, body):
    response = rust_server.post(f"/api/services/{body['id']}/calls", headers=auth(owner),
                                json={"id": str(uuid4()), "operation": "status", "body": {}})
    assert response.status_code == 200, response.text
    return response


def let_in(rust_server, owner, body, sent):
    response = read(rust_server, owner, body)
    assert response.json()["status_code"] == 200, response.text
    assert response.json()["result"]["ok"] is True
    for form in (SECRET, sent, base64.b64encode(sent.encode()).decode()):
        assert form not in response.text
    return response


def test_text_before_the_token_is_sent_verbatim_and_redacted(peer, rust_server):
    owner, _ = account()
    peer["gate"] = gate("Authorization", LEAD + SECRET)
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header="Authorization", lead=LEAD)
    assert saved.status_code == 200, saved.text
    assert SECRET not in saved.text and LEAD not in saved.text
    listed = rust_server.get("/api/services", headers=auth(owner))
    assert SECRET not in listed.text and LEAD not in listed.text
    let_in(rust_server, owner, body, LEAD + SECRET)
    # The same service refuses every other form of the token.
    other, saved = save(rust_server, owner, peer["origin"], auth="bearer")
    assert saved.status_code == 200, saved.text
    assert read(rust_server, owner, other).json()["status_code"] == 401


def test_a_refused_access_takes_the_corrected_text_under_the_same_id(peer, rust_server):
    """What the add dialog does after a 401: the same access, the revision it got, the token entered again."""
    owner, _ = account()
    peer["gate"] = gate("Authorization", LEAD + SECRET)
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header="Authorization", lead=LEAD[:-1])
    assert read(rust_server, owner, body).json()["status_code"] == 401
    corrected = rust_server.post("/api/services", headers=auth(owner),
                                 json={**body, "revision": saved.json()["revision"], "lead": LEAD})
    assert corrected.status_code == 200, corrected.text
    let_in(rust_server, owner, body, LEAD + SECRET)


@pytest.mark.parametrize("header", ["PRIVATE-TOKEN", "api_key", "apikey"])
def test_header_of_any_name_carries_the_token_alone(peer, rust_server, header):
    owner, _ = account()
    peer["gate"] = gate(header, SECRET)
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header=header)
    assert saved.status_code == 200, saved.text
    let_in(rust_server, owner, body, SECRET)


@pytest.mark.parametrize("header,value", [("X-API-KEY", SECRET), ("Authorization", "SSWS " + SECRET)])
def test_access_stored_before_the_text_existed_is_sent_unchanged(peer, rust_server, header, value):
    owner, user = account()
    peer["gate"] = gate(header, value)
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header=header)
    assert saved.status_code == 200, saved.text
    with connection() as db:
        row = db.execute("SELECT * FROM service_access WHERE id=%s", (body["id"],)).fetchone()
        stored = service_keys.service_config(row)
        stored.pop("lead", None)
        # Exactly what such a row holds: the word `Token` in `prefix`, which was never sent for a header of its own.
        stored.update(prefix="Token", token_secret=value)
        db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s",
                   (service_keys.service_cipher().encrypt(json.dumps(stored).encode()).decode(), body["id"]))
    response = read(rust_server, owner, body)
    assert response.json()["status_code"] == 200 and value not in response.text, response.text
    again = {**body, "revision": 1, "token_secret": "", "title": "Renamed"}
    assert rust_server.post("/api/services", headers=auth(owner), json=again).status_code == 200
    assert read(rust_server, owner, body).json()["status_code"] == 200


def test_changed_text_before_the_token_keeps_the_token(peer, rust_server):
    owner, _ = account()
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header="Authorization", lead=LEAD)
    assert saved.status_code == 200, saved.text
    changed = rust_server.post("/api/services", headers=auth(owner),
                               json={**body, "revision": 1, "token_secret": "", "lead": "Token "})
    assert changed.status_code == 200, changed.text
    peer["gate"] = gate("Authorization", "Token " + SECRET)
    let_in(rust_server, owner, body, "Token " + SECRET)


@pytest.mark.parametrize("header", ["Cookie", "Origin", "Referer"])
def test_a_token_in_a_header_the_request_does_not_set_arrives_also_after_a_redirect(peer, rust_server, header):
    owner, _ = account()
    body, saved = save(rust_server, owner, peer["origin"], auth="api_key", header=header)
    assert saved.status_code == 200, saved.text
    seen = []

    def service(headers):
        seen.append(headers.get(header))
        if len(seen) == 1:
            return 302, {}, [("Location", "/api/status?again")]
        return 200, {"ok": True}

    peer["gate"] = service
    assert read(rust_server, owner, body).json()["status_code"] == 200
    assert seen == [SECRET, SECRET]


@pytest.mark.parametrize("fields", [
    *({"header": name} for name in ["", "Host", "Content-Length", "Content-Type", "Accept",
                                    "Proxy-Authorization", "Sec-Fetch-Site", "Bad Name", "Authorization:", "1st",
                                    "X-A\r\nInjected: 1", "X-Key\n", "a" * 65]),
    *({"header": "Authorization", "lead": lead} for lead in ["a\r\nInjected: 1", "a\n", "a\tb", "ä "]),
    {"auth": "bearer", "lead": "Token "},
])
def test_unsendable_header_or_text_is_refused_and_nothing_is_stored(peer, rust_server, fields):
    owner, _ = account()
    _, saved = save(rust_server, owner, peer["origin"], **{"auth": "api_key", **fields})
    assert saved.status_code == 422, saved.text
    assert rust_server.get("/api/services", headers=auth(owner)).json() == []
