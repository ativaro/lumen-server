"""Private catalogue checks reuse their actor-scoped transaction, not new sessions."""

import inspect
from uuid import UUID

import pytest
from fastapi import HTTPException

from server import assistant_tools, content
from server.data_ownership import DataOwner
from server.db import connection
from test_auth import account
from test_native_tools import running


def test_private_catalogue_check_uses_the_same_rls_transaction(isolated_database, monkeypatch):
    client, user = account()
    task = running(client, user)
    original = content.personal_owner
    observed = []

    def owner(identity, *, transaction=None):
        if inspect.currentframe().f_back.f_code.co_name == "permitted":
            assert transaction is not None
            scope = transaction.execute(
                "SELECT current_user AS role,current_setting('lumen.user_id') AS actor,current_setting('transaction_isolation') AS isolation"
            ).fetchone()
            assert scope == {"role": "lumen_app", "actor": str(user["id"]), "isolation": "read committed"}
            observed.append(transaction)
        return original(identity, **({"transaction": transaction} if transaction is not None else {}))

    monkeypatch.setattr(content, "personal_owner", owner)
    names = {row["name"] for row in assistant_tools.catalogue(task)}
    assert observed and "lumen_notes_read" in names
    assert "lumen_vault_http_request" in names


def test_transaction_checks_and_default_path_both_deny_foreign_owner(isolated_database):
    _, user = account()
    _, other = account()
    own = DataOwner(UUID(str(user["id"])))
    foreign = DataOwner(UUID(str(other["id"])))
    assert content.personal_owner(user) == own
    with connection(user["id"]) as db:
        assert content.personal_owner(user, transaction=db) == own
        assert content.access(user, own, True, transaction=db) == "manager"
        with pytest.raises(HTTPException) as denied:
            content.access(user, foreign, transaction=db)
        assert denied.value.status_code == 403
        assert content.access(user, own, True, transaction=db) == "manager"
    with pytest.raises(HTTPException) as denied:
        content.access(user, foreign)
    assert denied.value.status_code == 403
