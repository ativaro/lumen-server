import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
from test_assistant_tools import task_for
from test_native_tools import running
from server import assistant_tools as tools, vault_catalogue as vault
from server.db import connection

pytestmark = pytest.mark.usefixtures("vault_storage")
ORIGIN = "https://vault-fixture.example"
SECRET = "synthetic-vault-only-secret-12345"


def setup(monkeypatch):
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", ORIGIN)
    client, user = account()
    version = str(uuid4())
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"fixture"
    client.post("/api/vault/personal/versions/" + version, content=blob).raise_for_status()
    entry = dict(id=str(uuid4()), title="Synthetic API", kind="token", origin=ORIGIN)
    body = dict(scope="personal", version_id=version, entries=[entry])
    client.put("/api/vault/assistant/catalogue", json=body).raise_for_status()
    return client, user, body, entry


def request(client, user, entry, *, task=None, identity=None):
    return tools.invoke(
        task or running(client, user), "lumen_vault_request",
        dict(scope="personal", entry_id=entry["id"], method="POST", path="/api/items",
             body={"name": "sample"}, reason="Create one item"),
        identity or uuid4(),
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


def test_exact_consent_cancel_replay_and_credential_reflection(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    calls = []

    def send(parsed, method, path, data, headers, **kw):
        calls.append((method, path, headers))
        return 200, {"content-type": "application/json"}, b'{"saved":true}'

    monkeypatch.setattr(vault.service_access, "https_request", send)
    proposal = request(client, user, entry)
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
    proposal = request(client, user, entry)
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
    proposal = request(client, user, entry)
    base = "/api/vault/assistant/requests/" + str(proposal["id"])
    assert client.post(base + "/approve", json=credential()).json() == {"state": "uncertain", "result": None}
    assert SECRET not in client.get(base).text


def test_version_expiry_disable_and_bearer_cannot_approve(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    monkeypatch.setattr(
        vault.service_access, "https_request", lambda *a, **k: pytest.fail("must never dispatch")
    )
    proposal = request(client, user, entry)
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

    proposal = request(client, user, entry)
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
        request(client, user, entry)
    client.delete("/api/vault/assistant/catalogue?scope=personal").raise_for_status()
    assert client.get("/api/vault/assistant/catalogue").json() == []
    assert client.post(base + "/approve", json=credential()).status_code == 409


def test_hidden_entry_disappears_from_search_requests_and_use(monkeypatch):
    client, user, body, entry = setup(monkeypatch)
    pending = request(client, user, entry)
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
        request(client, user, entry)


def test_hide_between_confirmation_and_dispatch_prevents_send(monkeypatch):
    from contextlib import contextmanager

    client, user, body, entry = setup(monkeypatch)
    pending = request(client, user, entry)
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
    pending = tools.invoke(
        running(reader, user), "lumen_vault_request",
        dict(scope=scope, entry_id=entry["id"], method="GET", path="/status", reason="Read service status"),
        uuid4(),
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
    pending = request(client, user, entry)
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


@pytest.mark.parametrize("change", ["cancelled", "failed", "interrupted", "generation", "lease"])
def test_task_change_after_proposal_prevents_browser_dispatch(monkeypatch, change):
    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    pending = request(client, user, entry, task=task)
    with connection() as db:
        if change == "generation":
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
        elif change == "lease":
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        else:
            db.execute("UPDATE tasks SET state=%s WHERE id=%s", (change, task["id"]))
    sent = []
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200})
    reply = client.post("/api/vault/assistant/requests/" + str(pending["id"]) + "/approve", json=credential())
    assert reply.status_code == 409, reply.text
    assert sent == []


def test_completed_task_keeps_its_exact_pending_action_and_replay_binding(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    identity = uuid4()
    pending = request(client, user, entry, task=task, identity=identity)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (task["id"],))
    assert request(client, user, entry, task=task, identity=identity)["id"] == pending["id"]
    other = running(client, user)
    with pytest.raises(HTTPException) as error:
        request(client, user, entry, task=other, identity=identity)
    assert error.value.status_code == 409
    sent = []
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200, "data": {}})
    path = "/api/vault/assistant/requests/" + str(pending["id"]) + "/approve"
    assert client.post(path, json=credential()).json()["state"] == "completed"
    assert client.post(path, json=credential()).status_code == 409
    assert sent == [True]


@pytest.mark.parametrize("change", ["revoke", "tasks", "vault_sync"])
def test_originating_device_rights_are_checked_again_for_browser_approval(monkeypatch, change):
    client, user, _, entry = setup(monkeypatch)
    device = client.post("/api/devices", json={"name": "Synthetic Vault task", "capabilities": ["tasks", "vault_sync"]}).json()
    task = running(client, user)
    with connection() as db:
        task = db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device["id"], task["id"])).fetchone()
    pending = request(client, user, entry, task=task)
    if change == "revoke":
        client.delete("/api/devices/" + device["id"]).raise_for_status()
    else:
        client.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": [c for c in ["tasks", "vault_sync"] if c != change]}).raise_for_status()
    sent = []
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200})
    reply = client.post("/api/vault/assistant/requests/" + str(pending["id"]) + "/approve", json=credential())
    assert reply.status_code == 403, reply.text
    assert sent == []


@pytest.mark.parametrize("change", ["cancelled", "device_revoke", "device_capability"])
def test_task_change_between_consumption_and_dispatch_does_not_send(monkeypatch, change):
    from contextlib import contextmanager
    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    if change != "cancelled":
        device = client.post("/api/devices", json={"name": "Synthetic dispatch", "capabilities": ["tasks", "vault_sync"]}).json()
        with connection() as db:
            task = db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device["id"], task["id"])).fetchone()
    pending = request(client, user, entry, task=task)
    original = vault.connection
    calls = 0

    @contextmanager
    def cancel_after_consumption(*args, **kwargs):
        nonlocal calls
        calls += 1
        first = calls == 1
        with original(*args, **kwargs) as db:
            yield db
        if first:
            with original() as db:
                if change == "cancelled":
                    db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
                elif change == "device_revoke":
                    db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
                else:
                    db.execute("UPDATE devices SET capabilities=ARRAY['tasks'] WHERE id=%s", (device["id"],))

    monkeypatch.setattr(vault, "connection", cancel_after_consumption)
    sent = []
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200})
    assert vault.execute(pending["id"], credential(), user)["result"] is None
    assert sent == []
    with pytest.raises(HTTPException) as error:
        vault.execute(pending["id"], credential(), user)
    assert error.value.status_code == 409


def test_legacy_unbound_request_fails_closed_without_rebinding(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    pending = request(client, user, entry)
    with connection() as db:
        db.execute("UPDATE vault_use_requests SET task_id=NULL,task_generation=NULL WHERE id=%s", (pending["id"],))
    monkeypatch.setattr(vault, "send_once", lambda *a: pytest.fail("legacy unbound proposal must not dispatch"))
    reply = client.post("/api/vault/assistant/requests/" + str(pending["id"]) + "/approve", json=credential())
    assert reply.status_code == 409
    with connection() as db:
        row = db.execute("SELECT task_id,task_generation FROM vault_use_requests WHERE id=%s", (pending["id"],)).fetchone()
    assert row == {"task_id": None, "task_generation": None}


def test_changed_generation_cannot_reuse_an_old_proposal_identity(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    identity = uuid4()
    request(client, user, entry, task=task, identity=identity)
    with connection() as db:
        newer = db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s RETURNING *", (task["id"],)).fetchone()
    with pytest.raises(HTTPException) as error:
        request(client, user, entry, task=newer, identity=identity)
    assert error.value.status_code == 409


def test_revoked_task_cannot_receive_a_late_result(monkeypatch):
    from contextlib import contextmanager
    client, user, _, entry = setup(monkeypatch)
    task = running(client, user)
    pending = request(client, user, entry, task=task)
    original = vault.connection
    calls = 0
    sent = []

    @contextmanager
    def cancel_after_io(*args, **kwargs):
        nonlocal calls
        calls += 1
        second = calls == 2
        with original(*args, **kwargs) as db:
            yield db
        if second:
            with original() as db:
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))

    monkeypatch.setattr(vault, "connection", cancel_after_io)
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200, "data": {"marker": "synthetic late result"}})
    reply = vault.execute(pending["id"], credential(), user)
    assert sent == [True]
    assert reply["result"] is None
    assert reply["state"] == "uncertain"
    with original() as db:
        row = db.execute("SELECT state,result FROM vault_use_requests WHERE id=%s", (pending["id"],)).fetchone()
    assert row == {"state": "uncertain", "result": None}


@pytest.mark.parametrize("change", ["revoke", "capability", "account", "group"])
def test_original_desktop_authority_is_locked_through_dispatch(monkeypatch, change):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    import threading
    import time
    from server import auth, devices, device_lifecycle

    client, user, _, entry = setup(monkeypatch)
    device = client.post("/api/devices", json={"name": "Synthetic locked dispatch", "capabilities": ["tasks", "vault_sync"]}).json()
    task = running(client, user)
    with connection() as db:
        task = db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device["id"], task["id"])).fetchone()
    pending = request(client, user, entry, task=task)
    admin = None
    if change == "account":
        admin, administrator = account()
        with connection() as db:
            db.execute("UPDATE users SET admin=true WHERE id=%s", (administrator["id"],))
    entered, release = threading.Event(), threading.Event()
    pids, sent = {}, []
    original = vault.connection
    calls = 0

    @contextmanager
    def dispatch_connection(*args, **kwargs):
        nonlocal calls
        calls += 1
        pids["dispatch_thread"] = threading.get_ident()
        second = calls == 2
        with original(*args, **kwargs) as db:
            if second:
                pids["dispatch"] = db.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            yield db

    module = {"revoke": device_lifecycle, "capability": devices, "account": auth, "group": devices}[change]
    mutation_connection = module.connection

    @contextmanager
    def observe_mutation(*args, **kwargs):
        with mutation_connection(*args, **kwargs) as db:
            if threading.get_ident() != pids.get("dispatch_thread"):
                pids["mutation"] = db.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            yield db

    def mutate():
        if change == "revoke":
            return client.delete("/api/devices/" + device["id"])
        if change == "capability":
            return client.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]})
        if change == "group":
            return client.put("/api/device-groups/" + str(uuid4()), json={"name": "Synthetic concurrent group", "devices": [device["id"]]})
        return admin.post("/api/people/" + str(user["id"]) + "/disable")

    def send(*args):
        entered.set()
        assert release.wait(10)
        sent.append(True)
        return {"http_status": 200, "data": {"synthetic": True}}

    monkeypatch.setattr(vault, "connection", dispatch_connection)
    monkeypatch.setattr(module, "connection", observe_mutation)
    monkeypatch.setattr(vault, "send_once", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatch = pool.submit(vault.execute, pending["id"], credential(), user)
        assert entered.wait(5)
        mutation = pool.submit(mutate)
        try:
            blocked = False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not mutation.done():
                if "mutation" in pids:
                    with connection() as db:
                        blockers = db.execute("SELECT pg_blocking_pids(%s) blockers", (pids["mutation"],)).fetchone()["blockers"]
                    if pids["dispatch"] in blockers:
                        blocked = True
                        break
                threading.Event().wait(0.01)
            assert blocked, "authority revocation committed while an old dispatch still held authority"
            assert sent == []
        finally:
            release.set()
        assert mutation.result(timeout=10).status_code == 200
        assert dispatch.result(timeout=10)["state"] in ("completed", "uncertain")
    assert sent == [True]


@pytest.mark.parametrize("expired", [False, True])
def test_original_mobile_actor_needs_a_current_session(monkeypatch, expired):
    from test_mobile_login import phone

    owner, user, _, entry = setup(monkeypatch)
    mobile = phone()
    login = mobile.post("/api/auth/mobile/password", json={"email": user["email"], "password": "a sufficiently long test phrase"})
    assert login.status_code == 200
    identity = mobile.get("/api/me").json()["user"]["device_id"]
    task = running(owner, user)
    with connection() as db:
        task = db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (identity, task["id"])).fetchone()
    pending = request(owner, user, entry, task=task)
    if expired:
        with connection() as db:
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (identity,))
    sent = []
    monkeypatch.setattr(vault, "send_once", lambda *a: sent.append(True) or {"http_status": 200, "data": {}})
    reply = owner.post("/api/vault/assistant/requests/" + str(pending["id"]) + "/approve", json=credential())
    assert reply.status_code == (403 if expired else 200), reply.text
    assert sent == ([] if expired else [True])


def test_catalogue_scope_query_preserves_legacy_listing_and_account_isolation(monkeypatch):
    client, user, personal, entry = setup(monkeypatch)
    shared = client.post("/api/vault/shared", json={"title": "Q08 scoped synthetic vault"}).json()
    scope = "shared/" + shared["id"]
    version = str(uuid4())
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"synthetic-ciphertext"
    client.post(
        "/api/vault/shared/" + shared["id"] + "/versions/" + version + "?epoch=1", content=blob
    ).raise_for_status()
    client.put(
        "/api/vault/assistant/catalogue", json={**personal, "scope": scope, "version_id": version}
    ).raise_for_status()
    assert {row["scope"] for row in client.get("/api/vault/assistant/catalogue").json()} == {
        "personal",
        scope,
    }
    assert len(vault.catalogues(user)) == 2
    for selected in ("personal", scope):
        rows = client.get("/api/vault/assistant/catalogue", params={"scope": selected}).json()
        assert len(rows) == 1 and rows[0]["scope"] == selected
        assert rows[0]["entries"] == [entry]
    stranger, _ = account()
    assert stranger.get("/api/vault/assistant/catalogue", params={"scope": scope}).json() == []
    assert (
        client.get("/api/vault/assistant/catalogue", params={"scope": "shared/" + str(uuid4())}).json() == []
    )
    assert client.get("/api/vault/assistant/catalogue", params={"scope": "unbounded"}).status_code == 422


@pytest.mark.parametrize("change", ["shared_revoke", "entry_removed", "new_version", "task_cancel"])
def test_no_new_result_publication_after_completed_authority_change(monkeypatch, change):
    from contextlib import contextmanager
    owner, owner_user, catalogue, entry = setup(monkeypatch)
    client, user = owner, owner_user
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"q12-opaque-transport-fixture"
    shared_route = None
    if change == "shared_revoke":
        client, user = account()
        shared = owner.post("/api/vault/shared", json={"title": "Q12 synthetic shared"})
        shared.raise_for_status()
        shared_route = "/api/vault/shared/" + shared.json()["id"]
        version = str(uuid4())
        owner.post(shared_route + f"/versions/{version}?epoch=1", content=blob).raise_for_status()
        owner.post(shared_route + "/members", json={"email": user["email"], "role": "reader"}).raise_for_status()
        catalogue = dict(scope="shared/" + shared.json()["id"], version_id=version, entries=[entry])
        client.put("/api/vault/assistant/catalogue", json=catalogue).raise_for_status()
    task = running(client, user)
    pending = tools.invoke(task, "lumen_vault_request", dict(
        scope=catalogue["scope"], entry_id=entry["id"], method="POST", path="/api/items",
        body={"name": "q12 synthetic"}, reason="One synthetic action"), uuid4())
    endpoint = "/api/vault/assistant/requests/" + str(pending["id"])
    original = vault.connection
    phases = 0
    sent = []
    changed = []

    def reply(*args, **kwargs):
        sent.append(True)
        return 200, {"content-type": "application/json"}, b'{"private_business_marker":"Q12-synthetic-authorized-reply"}'

    @contextmanager
    def change_after_io_commit(*args, **kwargs):
        nonlocal phases
        phases += 1
        after_dispatch = phases == 2
        with original(*args, **kwargs) as db:
            yield db
        # The dispatch transaction and its task/catalogue/version locks are now committed.
        # This is before execute enters its final result-publication transaction.
        if after_dispatch:
            assert len(sent) == 1
            if change == "shared_revoke":
                rotated = str(uuid4())
                response = owner.post(
                    shared_route + f"/versions/{rotated}?epoch=1&expected={catalogue['version_id']}&revoke={user['id']}",
                    content=blob + b"different-opaque-ciphertext")
                assert response.status_code == 200 and response.json()["applied"]
                assert response.json()["version"]["epoch"] == 2
                assert client.get(shared_route + "/versions").status_code == 404
                assert client.get("/api/vault/assistant/catalogue").json() == []
                changed.append("owner rotation epoch2 + reader revoked, API404")
            elif change == "entry_removed":
                client.put("/api/vault/assistant/catalogue", json={**catalogue, "entries": []}).raise_for_status()
                assert client.get("/api/vault/assistant/catalogue").json()[0]["entries"] == []
                changed.append("published entry removed, same version")
            elif change == "new_version":
                identity = str(uuid4())
                response = client.post(
                    f"/api/vault/personal/versions/{identity}?expected={catalogue['version_id']}", content=blob)
                assert response.status_code == 200 and response.json()["applied"]
                assert client.get("/api/vault/assistant/catalogue").json()[0]["stale"]
                changed.append("new current version, old catalogue stale")
            else:
                with original() as db:
                    db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
                changed.append("task cancelled, existing protected control")

    monkeypatch.setattr(vault.service_access, "https_request", reply)
    monkeypatch.setattr(vault, "connection", change_after_io_commit)
    response = client.post(endpoint + "/approve", json=credential())
    assert response.status_code == 200, (response.text, sent, changed, phases)
    observed = response.json()
    assert len(sent) == 1 and len(changed) == 1
    status_after = client.get(endpoint).status_code
    with original() as db:
        persisted = db.execute("SELECT state,result FROM vault_use_requests WHERE id=%s", (pending["id"],)).fetchone()
    print(json.dumps({"case": change, "after_dispatch_change": changed,
                      "dispatches": len(sent), "approve_state": observed["state"],
                      "approve_result_present": observed["result"] is not None,
                      "persisted_result_present": persisted["result"] is not None,
                      "request_status_after": status_after}))
    # This does not undo the remote action. It prevents a new response publication
    # after the relevant local access/version/entry authority has changed.
    assert observed == {"state": "uncertain", "result": None}
    assert persisted == {"state": "uncertain", "result": None}
    assert client.post(endpoint + "/approve", json=credential()).status_code == 409
    assert sent == [True]


@pytest.mark.parametrize("change", ["shared_revoke", "entry_removed", "new_version"])
def test_scope_authority_is_locked_through_final_result_commit(monkeypatch, change):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    import threading
    import time
    from server import vault_shared, vault_sync

    owner, owner_user, catalogue, entry = setup(monkeypatch)
    client, user = owner, owner_user
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"q12-publication-lock"
    shared_route = None
    if change == "shared_revoke":
        client, user = account()
        shared = owner.post("/api/vault/shared", json={"title": "Q12 publication lock"}).json()
        shared_route = "/api/vault/shared/" + shared["id"]
        version = str(uuid4())
        owner.post(shared_route + f"/versions/{version}?epoch=1", content=blob).raise_for_status()
        owner.post(shared_route + "/members", json={"email": user["email"], "role": "reader"}).raise_for_status()
        catalogue = dict(scope="shared/" + shared["id"], version_id=version, entries=[entry])
        client.put("/api/vault/assistant/catalogue", json=catalogue).raise_for_status()
    task = running(client, user)
    pending = tools.invoke(task, "lumen_vault_request", dict(
        scope=catalogue["scope"], entry_id=entry["id"], method="POST", path="/api/items",
        body={"name": "synthetic publication lock"}, reason="One synthetic action"), uuid4())
    entered, release = threading.Event(), threading.Event()
    pids, sent = {}, []
    original = vault.connection
    phases = 0

    class FinalPublication:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def execute(self, query, *args, **kwargs):
            if query.startswith("UPDATE vault_use_requests SET state=%s,result=%s"):
                # The successful guard savepoint has already been released here.
                pids["publication"] = self.db.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
                entered.set()
                assert release.wait(10)
            return self.db.execute(query, *args, **kwargs)

    @contextmanager
    def observe_vault(*args, **kwargs):
        nonlocal phases
        executing = threading.get_ident() == pids.get("execution_thread")
        if executing:
            phases += 1
        with original(*args, **kwargs) as db:
            if not executing and change == "entry_removed":
                pids["mutation"] = db.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            yield FinalPublication(db) if executing and phases == 3 else db

    module = vault_shared if change == "shared_revoke" else vault_sync
    mutation_connection = module.connection

    @contextmanager
    def observe_mutation(*args, **kwargs):
        with mutation_connection(*args, **kwargs) as db:
            pids["mutation"] = db.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            yield db

    def mutate():
        if change == "entry_removed":
            return client.put("/api/vault/assistant/catalogue", json={**catalogue, "entries": []})
        if change == "new_version":
            return client.post(f"/api/vault/personal/versions/{uuid4()}?expected={catalogue['version_id']}", content=blob)
        return owner.post(shared_route + f"/versions/{uuid4()}?epoch=1&expected={catalogue['version_id']}&revoke={user['id']}",
                          content=blob + b"rotated ciphertext")

    def approve():
        pids["execution_thread"] = threading.get_ident()
        return vault.execute(pending["id"], credential(), user)

    monkeypatch.setattr(vault, "connection", observe_vault)
    if change != "entry_removed":
        monkeypatch.setattr(module, "connection", observe_mutation)
    monkeypatch.setattr(vault, "send_once", lambda *args: sent.append(True) or {"http_status": 200, "data": {"synthetic": True}})
    with ThreadPoolExecutor(max_workers=2) as pool:
        publication = pool.submit(approve)
        if not entered.wait(5):
            publication.result(timeout=1)
            pytest.fail("Publication did not reach final update")
        mutation = pool.submit(mutate)
        try:
            blocked = False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not mutation.done():
                if "mutation" in pids:
                    with original() as db:
                        blockers = db.execute("SELECT pg_blocking_pids(%s) pids", (pids["mutation"],)).fetchone()["pids"]
                    if pids["publication"] in blockers:
                        blocked = True
                        break
                time.sleep(0.01)
            assert blocked, "Authority mutation must wait for the exact publication transaction"
        finally:
            release.set()
        assert publication.result(timeout=5) == {"state": "completed", "result": {"http_status": 200, "data": {"synthetic": True}}}
        mutation.result(timeout=5).raise_for_status()
    assert sent == [True]
    assert client.get("/api/vault/assistant/requests/" + str(pending["id"])).status_code == 404


@pytest.fixture
def request_lists(monkeypatch):
    client, user, personal, entry = setup(monkeypatch)
    owner, _ = account()
    shared = owner.post('/api/vault/shared', json={'title': 'Q08 request list fixture'}).json()
    route = '/api/vault/shared/' + shared['id']
    version = str(uuid4())
    blob = bytes.fromhex('03d9a29a67fb4bb501000400') + b'list-fixture'
    owner.post(route + '/versions/' + version + '?epoch=1', content=blob).raise_for_status()
    owner.post(route + '/members', json={'email': user['email'], 'role': 'reader'}).raise_for_status()
    shared_catalogue = dict(scope='shared/' + shared['id'], version_id=version, entries=[entry])
    client.put('/api/vault/assistant/catalogue', json=shared_catalogue).raise_for_status()
    task = running(client, user)
    pending = request(client, user, entry, task=task)
    other = tools.invoke(task, 'lumen_vault_request', dict(
        scope=shared_catalogue['scope'], entry_id=entry['id'], method='GET', path='/status', reason='Read status'), uuid4())
    from psycopg.types.json import Jsonb
    large = {'synthetic': 'x' * (1024 * 1024)}
    with connection(user['id']) as db:
        db.execute("UPDATE vault_use_requests SET result=%s,state='completed'", (Jsonb(large),))
        db.execute("UPDATE vault_use_requests SET expires=now()-interval '1 minute' WHERE id=%s", (pending['id'],))
    return dict(client=client, user=user, personal=personal, shared=shared_catalogue,
                pending=pending, other=other, owner=owner, route=route, blob=blob, large=large)


@pytest.mark.parametrize('scope_kind', ['personal', 'shared'])
def test_request_summary_selects_no_result_and_preserves_default_shape(request_lists, monkeypatch, scope_kind):
    from contextlib import contextmanager

    fixture = request_lists
    client, user = fixture['client'], fixture['user']
    scope = fixture[scope_kind]['scope']
    endpoint = '/api/vault/assistant/requests'
    default = client.get(endpoint).json()
    assert len(default) == 2 and all(row['result'] == fixture['large'] for row in default)
    assert client.get(endpoint, params={'summary': 'false'}).json() == default
    assert client.get(endpoint, params={'summary': 'true'}).json() == [{k: v for k, v in row.items() if k != 'result'} for row in default]
    assert {str(row['id']) for row in vault.requests(user)} == {row['id'] for row in default}
    expected = [{k: v for k, v in row.items() if k != 'result'} for row in default if row['scope'] == scope]
    assert len(expected) == 1 and expected[0]['expired'] == (scope_kind == 'personal')
    observed = []
    original = vault.connection

    @contextmanager
    def traced_connection(*args, **kwargs):
        with original(*args, **kwargs) as db:
            class Trace:
                def execute(self, query, values=()):
                    cursor = db.execute(query, values)
                    if query.startswith('SELECT ') and ' FROM vault_use_requests' in query:
                        observed.append((query, values, {column.name for column in cursor.description}))
                    return cursor
            yield Trace()

    with monkeypatch.context() as trace:
        trace.setattr(vault, 'connection', traced_connection)
        response = client.get(endpoint, params={'scope': scope, 'summary': 'true'})
    assert response.status_code == 200
    assert observed and all('result' not in columns for _, _, columns in observed), observed
    assert response.json() == expected
    assert all(' WHERE scope=%s' in sql and values == (scope,) for sql, values, _ in observed)
    assert client.get(endpoint, params={'scope': scope}).json() == [row for row in default if row['scope'] == scope]
    # The separate single-status endpoint deliberately keeps its legacy result.
    assert client.get(endpoint + '/' + expected[0]['id']).json()['result'] == fixture['large']


def test_request_scope_filters_before_limit_and_catalogue_loading(request_lists, monkeypatch):
    from contextlib import contextmanager

    fixture = request_lists
    client, user = fixture['client'], fixture['user']
    with connection(user['id']) as db:
        for _ in range(51):
            db.execute(
                "INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason,created,task_id,task_generation) "
                "SELECT %s,user_id,scope,version_id,entry_id,title,origin,action,reason,now()+interval '1 minute',task_id,task_generation "
                "FROM vault_use_requests WHERE id=%s", (uuid4(), fixture['other']['id']))
    endpoint = '/api/vault/assistant/requests'
    assert len(client.get(endpoint).json()) == 50
    assert all(row['scope'] == fixture['shared']['scope'] for row in client.get(endpoint).json())
    catalogue_queries = []
    original = vault.connection

    @contextmanager
    def trace_catalogues(*args, **kwargs):
        with original(*args, **kwargs) as db:
            class Trace:
                def execute(self, query, values=()):
                    if query.startswith('SELECT scope,version_id,entries,updated FROM vault_catalogues'):
                        catalogue_queries.append((query, values))
                    return db.execute(query, values)
            yield Trace()

    with monkeypatch.context() as trace:
        trace.setattr(vault, 'connection', trace_catalogues)
        response = client.get(endpoint, params={'scope': 'personal', 'summary': 'true'})
    assert response.status_code == 200 and [row['id'] for row in response.json()] == [str(fixture['pending']['id'])]
    assert catalogue_queries and all(' WHERE scope=%s' in sql and values == ('personal',) for sql, values in catalogue_queries)


@pytest.mark.parametrize('change', ['personal_stale', 'shared_stale', 'shared_revoke', 'entry_hidden'])
def test_scoped_request_summary_hides_inaccessible_or_stale_records(request_lists, change):
    fixture = request_lists
    client = fixture['client']
    scope = 'personal' if change in ('personal_stale', 'entry_hidden') else fixture['shared']['scope']
    endpoint = '/api/vault/assistant/requests'
    stranger, _ = account()
    assert stranger.get(endpoint, params={'scope': scope, 'summary': 'true'}).json() == []
    assert client.get(endpoint, params={'scope': 'shared/' + str(uuid4()), 'summary': 'true'}).json() == []
    assert client.get(endpoint, params={'scope': 'invalid', 'summary': 'true'}).status_code == 422
    assert client.get(endpoint, params={'scope': scope, 'summary': 'true'}).json()
    if change == 'entry_hidden':
        client.put('/api/vault/assistant/catalogue', json={**fixture['personal'], 'entries': []}).raise_for_status()
    elif change == 'personal_stale':
        client.post('/api/vault/personal/versions/' + str(uuid4()) + '?expected=' + fixture['personal']['version_id'],
                    content=fixture['blob'] + b'new').raise_for_status()
    else:
        query = '?epoch=1&expected=' + fixture['shared']['version_id']
        if change == 'shared_revoke':
            query += '&revoke=' + str(fixture['user']['id'])
        fixture['owner'].post(fixture['route'] + '/versions/' + str(uuid4()) + query,
                              content=fixture['blob'] + b'new').raise_for_status()
    response = client.get(endpoint, params={'scope': scope, 'summary': 'true'})
    assert response.status_code == 200 and response.json() == []
    assert 'synthetic' not in response.text
