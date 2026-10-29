"""Background header sync never sends mail, downloads bodies or rewrites sources."""

import pytest
from fastapi import HTTPException
from server import mail_transport
from server.db import connection
from test_inbox import setup
from test_auth import account
from test_desktop_inbox import connect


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


def test_manual_sync_runs_to_completion_privately_without_ui_or_mail_bodies(mailbox):
    from server.inbox_sync import tick

    owner, user, cfg, data, versions, calls = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    assert owner.post(path, json={}).status_code == 200
    for _ in range(4):
        tick(cfg["id"], user)
    status = owner.get(path).json()
    assert status["complete"] and status["folders_done"] == 2 and status["folders_total"] == 2
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM inbox_message_states WHERE account_id=%s", (cfg["id"],)
            ).fetchone()["n"]
            == 37
        )
        seed = db.execute(
            "SELECT id FROM inbox_message_states WHERE account_id=%s LIMIT 1", (cfg["id"],)
        ).fetchone()["id"]
    assert owner.get("/api/inbox/messages/" + str(seed) + "/thread").json()["coverage"] == "complete"
    foreign, _ = account()
    assert foreign.get(path).status_code == 404
    device, native = connect(owner, user, ["inbox"])
    assert native.get(path).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert native.get(path).status_code == 403
    assert "password" not in str(status) and len(calls) == 4


def test_deleted_messages_and_uid_reset_keep_original_references(mailbox):
    from server.inbox_sync import tick

    owner, user, cfg, data, versions, calls = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={}).raise_for_status()
    for _ in range(4):
        tick(cfg["id"], user)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT id FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=35",
            (cfg["id"],),
        ).fetchone()
    data["INBOX"].remove(35)
    owner.post(path, json={}).raise_for_status()
    tick(cfg["id"], user)
    tick(cfg["id"], user)
    assert owner.get("/api/inbox/messages/" + str(row["id"]) + "/reference").status_code == 404
    versions["INBOX"] = "2"
    owner.post(path, json={}).raise_for_status()
    tick(cfg["id"], user)
    tick(cfg["id"], user)
    assert owner.get("/api/inbox/messages/" + str(row["id"]) + "/reference").status_code == 409
    with connection(user["id"]) as db:
        assert db.execute("SELECT id FROM inbox_message_states WHERE id=%s", (row["id"],)).fetchone()


def test_provider_failure_preserves_cursor_and_never_echoes_credentials(mailbox, monkeypatch):
    from server.inbox_sync import tick

    owner, user, cfg, data, versions, calls = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    tick(cfg["id"], user)
    tick(cfg["id"], user)

    def failed(*args, **kwargs):
        raise ValueError("private-password-do-not-log")

    monkeypatch.setattr(mail_transport, "inbox", failed)
    tick(cfg["id"], user)
    status = owner.get(path).json()
    assert status["error"] and "private-password-do-not-log" not in str(status)
    assert owner.get("/api/inbox/accounts").json()[0]["id"] == cfg["id"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_message_states").fetchone()["n"] == 30


def test_current_foreground_headers_are_not_rejected_by_an_older_sync_snapshot(mailbox):
    from server.inbox_sync import tick
    from server.inbox_messages import remember_result

    owner, user, cfg, data, versions, calls = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    for _ in range(4):
        tick(cfg["id"], user)
    with connection(user["id"]) as db:
        mail = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        result = {
            "messages": [
                dict(uid=36, validity="1", folder="INBOX", subject="New arrival", sender="new@example.test")
            ]
        }
        remember_result(db, mail, user, result)
    identity = str(result["messages"][0]["reference_id"])
    assert owner.get("/api/inbox/messages/" + identity + "/reference").status_code == 200
    page = owner.get(path + "?folder=INBOX&visible=" + identity).json()
    assert page["gone"] == [] and any(str(row["reference_id"]) == identity for row in page["messages"])


def test_sync_rls_cannot_claim_another_users_account(mailbox):
    from psycopg.errors import InsufficientPrivilege

    owner, user, cfg, *_ = mailbox
    foreign, person = account()
    with pytest.raises(InsufficientPrivilege):
        with connection(person["id"]) as db:
            db.execute(
                "INSERT INTO inbox_sync_state(account_id,user_id) VALUES(%s,%s)", (cfg["id"], person["id"])
            )
    owner.post("/api/inbox/accounts/" + cfg["id"] + "/sync",json={}).raise_for_status()
    with pytest.raises(InsufficientPrivilege):
        with connection(person["id"]) as db:
            db.execute("INSERT INTO inbox_sync_folders(account_id,user_id,folder) VALUES(%s,%s,'INBOX')",(cfg["id"],person["id"]))


def test_vanished_uid_during_backfill_refreshes_inventory_instead_of_looping(mailbox):
    from server.inbox_sync import tick

    owner, user, cfg, data, versions, calls = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    tick(cfg["id"], user)
    tick(cfg["id"], user)
    data["INBOX"].remove(5)
    for _ in range(4):
        tick(cfg["id"], user)
    assert owner.get(path).json()["complete"]


def test_background_sync_is_enqueued_once_in_a_separate_mail_queue(mailbox):
    import os
    import procrastinate
    from server.inbox_sync import enqueue, process

    owner, user, cfg, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    app = procrastinate.App(
        connector=procrastinate.SyncPsycopgConnector(conninfo=os.environ["LUMEN_DATABASE_URL"])
    )
    with app.open():
        app.schema_manager.apply_schema()
        with connection() as db:
            enqueue(db, app)
        with connection() as db:
            assert not db.execute(
                "SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'"
            ).fetchone()
        owner.post(path, json={})
        with connection() as db:
            enqueue(db, app)
            enqueue(db, app)
            jobs = db.execute(
                "SELECT task_name,queue_name FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'"
            ).fetchall()
            assert len(jobs) == 1 and jobs[0]["queue_name"] == "inbox-sync"
        process()
        assert owner.get(path).json()["folders_total"] == 2


def test_foreground_move_is_not_hidden_by_an_older_folder_inventory(mailbox):
    from server.inbox_sync import tick

    owner, user, cfg, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    for _ in range(4):
        tick(cfg["id"], user)
    with connection(user["id"]) as db:
        row = db.execute(
            "UPDATE inbox_message_states SET folder='U2VudA',uid=999,updated=now(),revision=revision+1 WHERE account_id=%s AND folder='INBOX' AND uid=35 RETURNING id",
            (cfg["id"],),
        ).fetchone()
    identity = str(row["id"])
    assert owner.get("/api/inbox/messages/" + identity + "/reference").status_code == 200
    assert owner.get(path + "?folder=INBOX&visible=" + identity).json()["gone"] == [identity]
    assert any(
        str(row["reference_id"]) == identity for row in owner.get(path + "?folder=U2VudA").json()["messages"]
    )


def test_oversized_inventory_stays_partial_and_is_not_published(mailbox, monkeypatch):
    from server.inbox_sync import tick

    owner, user, cfg, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    tick(cfg["id"], user)
    remote = mail_transport.inbox

    def huge(*args, **kwargs):
        value = remote(*args, **kwargs)
        value["inventory_uids"] = [str(i) for i in range(1, 100002)]
        return value

    monkeypatch.setattr(mail_transport, "inbox", huge)
    tick(cfg["id"], user)
    state = owner.get(path).json()
    assert not state["complete"] and "100000" in state["error"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_message_states").fetchone()["n"] == 0


def test_reply_keeps_private_original_headers_after_provider_deletion(mailbox):
    from server.inbox_sync import tick

    owner, user, cfg, data, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    owner.post(path, json={})
    for _ in range(4):
        tick(cfg["id"], user)
    with connection(user["id"]) as db:
        source = db.execute(
            "SELECT id FROM inbox_message_states WHERE account_id=%s AND folder='INBOX' AND uid=35",
            (cfg["id"],),
        ).fetchone()["id"]
    data["INBOX"].remove(35)
    owner.post(path, json={})
    tick(cfg["id"], user)
    tick(cfg["id"], user)
    assert owner.get("/api/inbox/messages/" + str(source) + "/reference").status_code == 404
    from uuid import uuid4

    payload = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["sender@example.test"],
        subject="Re: Offer",
        body="Keep this reply",
        source_id=str(source),
    )
    reply = owner.post("/api/inbox/drafts", json=payload)
    assert reply.status_code == 200, reply.text
    assert reply.json()["body"] == "Keep this reply"
    with connection(user["id"]) as db:
        row = db.execute("SELECT details FROM mail_drafts WHERE id=%s", (payload["id"],)).fetchone()
        assert row["details"]["in_reply_to"] == "<INBOX-35@example.test>"
