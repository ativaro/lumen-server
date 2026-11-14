"""Background header sync never sends mail, downloads bodies or rewrites sources."""

import pytest
from fastapi import HTTPException
from database import connection
from test_inbox import setup
from test_auth import account


@pytest.fixture
def mailbox(monkeypatch, tmp_path, isolated_database):
    """A configured mail account with background polling off; the native owner reads its IMAP server."""
    owner, user, cfg = setup(monkeypatch, tmp_path)
    pref = owner.get("/api/inbox/preferences").json()
    owner.put("/api/inbox/preferences", json={**pref, "poll_minutes": 0}).raise_for_status()
    data = {"INBOX": list(range(1, 36)), "U2VudA": [1, 2]}
    versions = {"INBOX": "1", "U2VudA": "1"}
    return owner, user, cfg, data, versions, []




