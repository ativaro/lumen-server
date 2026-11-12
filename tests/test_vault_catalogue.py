import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from test_assistant_tools import task_for
from server import assistant_tools as tools, vault_catalogue as vault
from server.db import connection

pytestmark = pytest.mark.usefixtures("vault_storage")
ORIGIN = "https://vault-fixture.example"
SECRET = "synthetic-vault-only-secret-12345"


def setup(monkeypatch, origin=ORIGIN):
    # Set before the first native request: the native owner reads deployment origins at start.
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", origin)
    client, user = account()
    version = str(uuid4())
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"fixture"
    client.post("/api/vault/personal/versions/" + version, content=blob).raise_for_status()
    entry = dict(id=str(uuid4()), title="Synthetic API", kind="token", origin=origin)
    body = dict(scope="personal", version_id=version, entries=[entry])
    client.put("/api/vault/assistant/catalogue", json=body).raise_for_status()
    return client, user, body, entry


def request(user, entry):
    return vault.propose(
        user,
        uuid4(),
        "personal",
        entry["id"],
        vault.Action(method="POST", path="/api/items", body={"name": "sample"}),
        "Create one item",
    )


def credential():
    return dict(
        origin=ORIGIN, auth="bearer", header="X-API-Key", id_header="", token_id="", token_secret=SECRET
    )


def test_catalogue_allowlist_account_scope_and_locked_model_visibility(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    stranger, _ = account()
    assert stranger.get("/api/vault/assistant/catalogue").json() == []
    for key in ("password", "username", "notes", "fields"):
        changed = {**body, "entries": [{**entry, key: SECRET}]}
        assert client.put("/api/vault/assistant/catalogue", json=changed).status_code == 422
    assert (
        client.put(
            "/api/vault/assistant/catalogue",
            json={**body, "entries": [{**entry, "origin": ORIGIN + "/?token=hidden"}]},
        ).status_code
        == 400
    )
    rows = tools.invoke(task_for(user), "lumen_vault_entries", {}, uuid4())
    assert rows["entries"][0]["title"] == "Synthetic API"
    assert rows["requires_confirmation"] and not rows["secrets_available"]
    assert SECRET not in json.dumps(rows)
    assert not any("approve" in x["name"] for x in tools.catalogue(task_for(user)))


def test_assistant_catalogue_distinguishes_stored_login_from_supported_api_and_stale_absence(monkeypatch):
    client, user, body, token = setup(monkeypatch)
    login = dict(id=str(uuid4()), title="Synthetic login", kind="login", origin="")
    client.put("/api/vault/assistant/catalogue", json={**body, "entries": [token, login]}).raise_for_status()
    result = tools.invoke(task_for(user), "lumen_vault_entries", {}, uuid4())
    assert result["catalogue_state"] == "current"
    assert result["catalogue_scope"] == "published_entries"
    by_id = {entry["id"]: entry for entry in result["entries"]}
    assert by_id[token["id"]]["api_request_supported"] is True
    assert by_id[login["id"]]["api_request_supported"] is False
    assert by_id[login["id"]]["kind"] == "login"
    unmatched = tools.invoke(task_for(user), "lumen_vault_entries", dict(query="not-in-published-labels"), uuid4())
    assert unmatched["entries"] == [] and unmatched["catalogue_state"] == "current"
    newer = str(uuid4())
    client.post("/api/vault/personal/versions/" + newer, params=dict(expected=body["version_id"]),
                content=bytes.fromhex("03d9a29a67fb4bb501000400") + b"new").raise_for_status()
    stale = tools.invoke(task_for(user), "lumen_vault_entries", {}, uuid4())
    assert stale["entries"] == [] and stale["catalogue_state"] == "needs_refresh"
    other, stranger = account()
    unpublished = tools.invoke(task_for(stranger), "lumen_vault_entries", {}, uuid4())
    assert unpublished["entries"] == [] and unpublished["catalogue_state"] == "not_published"


def test_exact_consent_cancel_replay_and_credential_reflection(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    calls = []

    def send(parsed, method, path, data, headers, **kw):
        calls.append((method, path, headers))
        return 200, {"content-type": "application/json"}, b'{"saved":true}'

    monkeypatch.setattr(vault.service_access, "https_request", send)
    proposal = request(user, entry)
    assert calls == [] and proposal["state"] == "pending"
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    stranger, _ = account()
    assert stranger.post(base + "/approve", json=credential()).status_code == 409
    assert (
        client.post(base + "/approve", json=credential(), headers={"X-Lumen-CSRF": "wrong"}).status_code
        == 403
    )
    assert calls == []
    client.post(base + "/decline").raise_for_status()
    assert client.post(base + "/approve", json=credential()).status_code == 409
    assert calls == []
    proposal = request(user, entry)
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    result = client.post(base + "/approve", json=credential())
    assert result.status_code == 200 and result.json()["state"] == "completed", result.text
    assert len(calls) == 1 and calls[0][2]["Authorization"] == "Bearer " + SECRET
    assert client.post(base + "/approve", json=credential()).status_code == 409
    assert len(calls) == 1
    assert SECRET not in client.get(base).text
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: (200, {"content-type": "application/json"}, json.dumps({"token": SECRET}).encode()),
    )
    proposal = request(user, entry)
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    assert client.post(base + "/approve", json=credential()).json() == {"state": "uncertain", "result": None}
    assert SECRET not in client.get(base).text


def test_version_expiry_disable_and_bearer_cannot_approve(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    monkeypatch.setattr(
        vault.service_access, "https_request", lambda *a, **k: pytest.fail("must never dispatch")
    )
    proposal = request(user, entry)
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    device = client.post(
        "/api/devices", json={"name": "Synthetic Vault", "capabilities": ["vault_sync"]}
    ).json()
    from fastapi.testclient import TestClient
    from server.app import app

    native = TestClient(
        app, headers={"Authorization": "Bearer " + device["token"], "Origin": "http://testserver"}
    )
    assert native.post(base + "/approve", json=credential()).status_code == 401
    with connection() as db:
        db.execute(
            "UPDATE vault_use_requests SET expires=now()-interval '1 second' WHERE id=%s", (proposal["id"],)
        )
    assert client.post(base + "/approve", json=credential()).status_code == 409

    proposal = request(user, entry)
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"new"
    client.post(
        "/api/vault/personal/versions/" + str(uuid4()) + "?expected=" + body["version_id"], content=blob
    ).raise_for_status()
    assert client.get("/api/vault/assistant/catalogue").json()[0]["stale"]
    assert client.get("/api/vault/assistant/catalogue").json()[0]["entries"] == []
    assert vault.entries(user)["entries"] == []
    assert client.get(base).status_code == 404
    assert client.post(base + "/approve", json=credential()).status_code == 409
    with pytest.raises(HTTPException):
        request(user, entry)
    client.delete("/api/vault/assistant/catalogue?scope=personal").raise_for_status()
    assert client.get("/api/vault/assistant/catalogue").json() == []
    assert client.post(base + "/approve", json=credential()).status_code == 409


def test_hidden_entry_disappears_from_search_requests_and_use(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    pending = request(user, entry)
    base = "/api/vault/assistant/requests/" + str(pending["id"])
    monkeypatch.setattr(vault, "send_once", lambda *a: pytest.fail("hidden entry must not dispatch"))
    client.put("/api/vault/assistant/catalogue", json={**body, "entries": []}).raise_for_status()
    for query in ("", entry["title"], entry["origin"]):
        result = vault.entries(user, query)
        assert result["entries"] == [] and result["next_offset"] is None
    assert client.get("/api/vault/assistant/requests").json() == []
    assert client.get(base).status_code == 404
    assert client.post(base + "/approve", json=credential()).status_code == 409
    with pytest.raises(HTTPException):
        request(user, entry)


def test_hide_between_confirmation_and_dispatch_prevents_send(monkeypatch):
    from contextlib import contextmanager

    client, user, body, entry = setup(monkeypatch)
    pending = request(user, entry)
    original = vault.connection
    connections = 0

    @contextmanager
    def hide_after_consuming(*args, **kwargs):
        nonlocal connections
        connections += 1
        current = connections
        with original(*args, **kwargs) as db:
            yield db
        if current == 1:
            with original(user["id"]) as db:
                db.execute("UPDATE vault_catalogues SET entries='[]'::jsonb WHERE scope='personal'")

    monkeypatch.setattr(vault, "connection", hide_after_consuming)
    monkeypatch.setattr(vault, "send_once", lambda *a: pytest.fail("hidden entry must not dispatch"))
    result = vault.execute(pending["id"], credential(), user)
    assert result["result"] is None


def test_shared_membership_revocation_hides_labels_and_denies_use(monkeypatch):
    owner, _, _, entry = setup(monkeypatch)
    reader, user = account()
    shared = owner.post("/api/vault/shared", json={"title": "Synthetic shared"}).json()
    route = "/api/vault/shared/" + shared["id"]
    version = str(uuid4())
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"shared-fixture"
    owner.post(route + "/versions/" + version + "?epoch=1", content=blob).raise_for_status()
    owner.post(route + "/members", json={"email": user["email"], "role": "reader"}).raise_for_status()
    scope = "shared/" + shared["id"]
    reader.put(
        "/api/vault/assistant/catalogue", json=dict(scope=scope, version_id=version, entries=[entry])
    ).raise_for_status()
    pending = vault.propose(
        user, uuid4(), scope, entry["id"], vault.Action(path="/status"), "Read service status"
    )
    assert reader.get("/api/vault/assistant/catalogue").json()[0]["entries"] == [entry]
    rotated = str(uuid4())
    owner.post(
        route + "/versions/" + rotated + "?epoch=1&expected=" + version + "&revoke=" + str(user["id"]),
        content=blob + b"new-key",
    ).raise_for_status()
    assert reader.get("/api/vault/assistant/catalogue").json() == []
    assert reader.get("/api/vault/assistant/requests").json() == []
    assert (
        reader.post(
            "/api/vault/assistant/requests/" + str(pending["id"]) + "/approve", json=credential()
        ).status_code
        == 404
    )


def test_native_mcp_exposes_labels_and_proposal_but_no_approval_or_secret(monkeypatch):
    from server import native_tools
    from test_native_tools import running, rpc

    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    monkeypatch.setattr(
        vault.service_access, "https_request", lambda *a, **k: pytest.fail("MCP must not dispatch")
    )
    with native_tools.binding(task, lambda: None) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert "lumen_vault_entries" in {r["name"] for r in listing}
        assert not any("approve" in r["name"] for r in listing)
        result = rpc(native, "tools/call", dict(name="lumen_vault_entries", arguments={}), 2).json()["result"]
        assert entry["title"] in result["content"][0]["text"] and SECRET not in str(result)
        result = rpc(
            native,
            "tools/call",
            dict(
                name="lumen_vault_request",
                arguments=dict(
                    scope="personal", entry_id=entry["id"], method="GET", path="/status", reason="Read status"
                ),
            ),
            3,
        ).json()["result"]
        assert json.loads(result["content"][0]["text"])["state"] == "pending"


def test_parallel_confirmation_sends_only_once(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    client, user, _, entry = setup(monkeypatch)
    pending = request(user, entry)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def send(cfg, action):
        calls.append(True)
        started.set()
        assert release.wait(5)
        return {"http_status": 200, "data": {}, "untrusted_content": True}

    monkeypatch.setattr(vault, "send_once", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(vault.execute, pending["id"], credential(), user)
        assert started.wait(5)
        try:
            with pytest.raises(HTTPException) as error:
                vault.execute(pending["id"], credential(), user)
            assert error.value.status_code == 409
        finally:
            release.set()
        assert first.result()["state"] == "completed"
    assert len(calls) == 1
