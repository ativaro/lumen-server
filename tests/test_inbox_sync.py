"""Background header sync never sends mail, downloads bodies or rewrites sources."""

import pytest
from fastapi import HTTPException
from server import mail_transport  # MANUAL
from database import connection
from test_inbox import setup
from test_auth import account


@pytest.fixture
def mailbox(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    pref = owner.get("/api/inbox/preferences").json()
    owner.put("/api/inbox/preferences", json={**pref, "poll_minutes": 0}).raise_for_status()
    data = {"INBOX": list(range(1, 36)), "U2VudA": [1, 2]}
    versions = {"INBOX": "1", "U2VudA": "1"}
    calls = []

    def remote(*args, **kwargs):
        folder = kwargs.get("folder", "INBOX")
        before = kwargs.get("before")
        calls.append((folder, before, kwargs))
        assert kwargs.get("uid") is None
        if kwargs.get("listing"):
            return {"folders": [{"id": k, "name": k} for k in data], "truncated": False}
        if kwargs.get("validity") is not None and str(kwargs["validity"]) != versions[folder]:
            raise HTTPException(409, "Mailbox reset")
        selected = sorted([i for i in data[folder] if before is None or i < before], reverse=True)[:30]
        result = {
            "messages": [
                dict(
                    uid=i,
                    validity=versions[folder],
                    folder=folder,
                    subject="Offer " + str(i),
                    sender="sender@example.test",
                    to=cfg["address"],
                    sent="2026-10-29T09:00:00Z",
                    message_id=f"<{folder}-{i}@example.test>",
                )
                for i in selected
            ],
            "validity": versions[folder],
            "before": min(selected) if len(selected) == 30 else None,
        }
        if kwargs.get("inventory"):
            result["inventory_uids"] = [str(i) for i in data[folder]]
        return result

    monkeypatch.setattr(mail_transport, "inbox", remote)
    return owner, user, cfg, data, versions, calls




