"""Synthetic intent, transaction and mobile delivery boundaries; no live services or keys."""

from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest

from server import vault_catalogue as vault
from server.db import connection
from test_auth import account
from test_vault_catalogue import credential, request, setup
from test_vault_http import credentials, login, propose
from test_vault_remote_unlock import mobile

pytestmark = pytest.mark.usefixtures("vault_storage")
CHANNEL = "lumen_vault_use"


def test_unapproved_target_persists_intent_and_stays_blocked_before_network(monkeypatch):
    client, user, _, entry = login(monkeypatch, "http://synthetic-unapproved.example:8123")
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "")
    monkeypatch.setattr(
        vault.service_access, "https_request", lambda *a, **kw: pytest.fail("unapproved target dispatched")
    )
    row = propose(user, entry)
    assert row["state"] == "pending" and row["target_approval_required"] is True
    assert row["can_approve_target"] is False
    route = "/api/vault/assistant/requests/" + str(row["id"])
    assert client.get(route).json()["target_approval_required"] is True
    assert (
        client.post(route + "/approve", json=credentials(entry["origin"], allow_plaintext=True)).status_code
        == 400
    )
    with connection(user["id"]) as db:
        assert (
            db.execute("SELECT state FROM vault_use_requests WHERE id=%s", (row["id"],)).fetchone()["state"]
            == "pending"
        )
    # The native owner reads deployment defaults at start; an administrator approval is live.
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')", (entry["origin"], user["id"]))
    try:
        monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", entry["origin"])
        assert client.get(route).json()["target_approval_required"] is False
    finally:
        with connection() as db:
            db.execute("DELETE FROM service_origins WHERE origin=%s AND approved_by=%s", (entry["origin"], user["id"]))


def test_target_approval_capability_requires_full_browser_admin(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    row = request(user, entry)
    route = "/api/vault/assistant/requests/" + str(row["id"])
    assert client.get(route).json()["can_approve_target"] is False
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert client.get(route).json()["can_approve_target"] is True
    phone = mobile(user)
    assert phone.get(route).json()["can_approve_target"] is False
    assert (
        phone.post("/api/services/origins", json={"origin": "https://unapproved.invalid"}).status_code == 403
    )
    # Even a projected identity carrying a stale admin bit must not advertise elevation.
    projected = dict(user, admin=True, device_id=uuid4(), device_kind="desktop")
    monkeypatch.setattr(vault, "lock", lambda *a: None)
    assert vault.status(row["id"], projected)["can_approve_target"] is False
    other, _ = account()
    assert other.get(route).status_code == 404


def test_legacy_token_intent_survives_target_block_and_revocation_stays_live(monkeypatch):
    client, user, _, entry = setup(monkeypatch)
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "")
    monkeypatch.setattr(
        vault.service_access, "https_request", lambda *a, **kw: pytest.fail("target gate bypassed")
    )
    row = request(user, entry)
    route = "/api/vault/assistant/requests/" + str(row["id"])
    assert row["state"] == "pending" and row["target_approval_required"] is True
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", entry["origin"])
    assert client.get(route).json()["target_approval_required"] is False
    # Revoking a target after review still blocks final execution.
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "")
    assert client.post(route + "/approve", json=credential()).status_code == 400
    assert client.get(route).json()["state"] == "pending"


def test_only_new_committed_intents_emit_notification(monkeypatch):
    import os

    client, user, _, entry = setup(monkeypatch)
    identity, action = uuid4(), vault.Action(path="/status")
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as listener:
        listener.execute("LISTEN " + CHANNEL)
        original = vault.connection
        transactions = []

        @contextmanager
        def before_commit(user_id=None):
            with original(user_id) as db:
                first = not transactions
                transactions.append(db)
                yield db
                if first:
                    assert list(listener.notifies(timeout=0.1)) == []

        with monkeypatch.context() as patch:
            patch.setattr(vault, "connection", before_commit)
            vault.propose(user, identity, "personal", entry["id"], action, "Read status")
        notes = list(listener.notifies(timeout=0.2, stop_after=1))
        assert [n.payload for n in notes] == [str(identity)]
        vault.propose(user, identity, "personal", entry["id"], action, "Read status")
        assert list(listener.notifies(timeout=0.1)) == []

        @contextmanager
        def rollback(user_id=None):
            with original(user_id) as db:
                yield db
                raise RuntimeError("synthetic transaction rollback")

        monkeypatch.setattr(vault, "connection", rollback)
        rolled_back = uuid4()
        with pytest.raises(RuntimeError):
            vault.propose(user, rolled_back, "personal", entry["id"], action, "Read status")
        assert list(listener.notifies(timeout=0.1)) == []
    with connection(user["id"]) as db:
        assert db.execute("SELECT id FROM vault_use_requests WHERE id=%s", (rolled_back,)).fetchone() is None
