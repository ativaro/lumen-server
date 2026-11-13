"""Native observation admission uses current sources and the existing durable task contract."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import json
import time

import pytest
from psycopg.types.json import Jsonb
from server.db import connection
from server.rust_tools import _run
from test_project_watch import setup_watch
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer
from rust_tool_fixture import drive_tools as drive_tools


@pytest.fixture
def probe(isolated_database, rust_server):
    def run(row, **change):
        return _run("routines", dict(operation="probe", id=str(row["id"]), revision=row["revision"], **change), mode="routine-jobs")["task_id"]
    return run


def task(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def edit(sql, params):
    with connection() as db:
        db.execute(sql, params)


def test_capture_and_task_match_existing_sources(probe):
    from server.project_watch import capture
    client, user, project, _, note, row = setup_watch()
    with connection(user["id"]) as db:
        snapshot, _, _ = capture(db, project, [note["id"]], content=False)
    identity = probe(row)
    created = task(identity)
    assert created["watch_snapshot"] == snapshot
    assert created["context_ids"] == [note["id"]]
    assert str(created["routine_id"]) == row["id"] and created["routine_revision"] == row["revision"]
    assert created["data_owner"] == user["data_owner"]
    assert created["conversation_id"] == created["id"]
    assert not created["tools_enabled"] and not created["manual_run"]
    assert len(created["engine_trace"]["automation_origin"]) == 1
    assert client.get("/api/tasks/" + identity).status_code == 200
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM outbox WHERE task_id=%s", (identity,)).fetchone()["n"] == 1


def test_duplicate_and_parallel_probes_queue_once(probe):
    *_, row = setup_watch()
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: probe(row), range(12)))
    assert len([x for x in results if x]) == 1
    identity = next(x for x in results if x)
    assert probe(row) is None
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (identity,))
    assert probe(row) is None
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["n"] == 1


@pytest.mark.parametrize("state", ["disabled", "revision", "inactive", "revoked", "quiet"])
def test_current_authority_and_quiet_hours_prevent_tasks(probe, state):
    _, user, _, _, note, row = setup_watch()
    if state == "disabled":
        edit("UPDATE routines SET enabled=false WHERE id=%s", (row["id"],))
    elif state == "revision":
        edit("UPDATE routines SET revision=revision+1 WHERE id=%s", (row["id"],))
    elif state == "inactive":
        edit("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    elif state == "revoked":
        edit("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    else:
        now = datetime.now(timezone.utc).hour
        edit("UPDATE routines SET timezone='UTC',quiet_start=%s,quiet_end=%s WHERE id=%s", (now, (now + 1) % 24, row["id"]))
    assert probe(row) is None
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
        if state == "revoked":
            current = db.execute("SELECT enabled,revision,project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()
            assert not current["enabled"] and current["revision"] == row["revision"] + 1
            assert "Quellen" in current["project_error"]


def test_retry_cap_waits_for_real_change(probe):
    client, _, _, _, note, row = setup_watch()
    identities = []
    for attempt in range(1, 4):
        identity = probe(row)
        identities.append(identity)
        assert identity
        created = task(identity)
        assert (created["idempotency_key"].endswith(":retry:" + str(attempt))) == (attempt > 1)
        edit("UPDATE tasks SET state='failed' WHERE id=%s", (identity,))
    assert probe(row) is None
    with connection() as db:
        assert "drei Versuchen" in db.execute("SELECT project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()["project_error"]
    note = client.patch("/api/documents/" + note["id"], json={**note, "body": "A new source fact"}).json()
    next_id = probe(row)
    assert next_id and next_id not in identities


def test_due_review_can_use_reserved_budget(probe):
    client, user, _, _, _, row = setup_watch()
    assert client.put("/api/automation-budget", json={"daily_limit": 8, "revision": 0}).status_code == 200
    first = probe(row)
    edit("UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE id=%s", (first,))
    with connection() as db:
        for _ in range(6):
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,prompt,title,kind,idempotency_key,request_hash,routine_id,state,created) VALUES(%s,%s,%s,%s,'previous','previous','assistant',%s,'synthetic',%s,'completed',now()-interval '1 hour')", (uuid4(), user["data_owner"], user["id"], first, str(uuid4()), row["id"]))
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s", (row["id"],))
    identity = probe(row)
    assert identity and task(identity)["watch_review_at"]
    assert client.get("/api/automation-budget").json()["priority_remaining"] == 0
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (identity,))
    edit("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT next_run,next_review_at FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert current["next_run"] > datetime.now(timezone.utc) + timedelta(hours=22)
        assert current["next_review_at"] is not None


@pytest.mark.parametrize("signatures", [["a", "a", "a"], ["a", "b", "a", "b", "a", "b"]])
def test_repeated_reviews_pause_only_that_topic(probe, signatures):
    _, user, _, _, _, row = setup_watch()
    first = probe(row)
    first_task = task(first)
    edit("UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE id=%s", (first,))
    with connection() as db:
        for i, signature in enumerate(signatures):
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,prompt,title,kind,idempotency_key,request_hash,routine_id,routine_revision,state,watch_snapshot,watch_review_at,engine_trace,created) VALUES(%s,%s,%s,%s,'review','review','assistant',%s,'synthetic',%s,%s,'completed',%s,now(),%s,now()-(%s*interval '1 second'))", (uuid4(), user["data_owner"], user["id"], first, str(uuid4()), row["id"], row["revision"], Jsonb(first_task["watch_snapshot"]), Jsonb({"watch_progress": signature}), i))
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT enabled,revision,project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert not current["enabled"] and current["revision"] == row["revision"] + 1
        assert "ohne Fortschritt" in current["project_error"]


def test_burst_retains_source_cursor_and_does_not_disable(probe):
    _, user, _, _, _, row = setup_watch()
    first = probe(row)
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (first,))
    with connection() as db:
        for _ in range(5):
            db.execute("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,prompt,title,kind,idempotency_key,request_hash,routine_id,state) VALUES(%s,%s,%s,%s,'other','other','assistant',%s,'synthetic',%s,'completed')", (uuid4(), user["data_owner"], user["id"], first, str(uuid4()), row["id"]))
        db.execute("UPDATE routines SET next_review_at=now()-interval '1 second',last_event=0 WHERE id=%s", (row["id"],))
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT enabled,last_event,next_run,project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert current["enabled"] and current["last_event"] == 0
        assert current["next_run"] > datetime.now(timezone.utc) + timedelta(minutes=4)
        assert "kurzer Zeit" in current["project_error"]


def test_causal_loop_stops_reentered_routine(probe):
    client, _, _, _, note, row = setup_watch()
    first = probe(row)
    origin = task(first)["engine_trace"]["automation_origin"]
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (first,))
    client.patch("/api/documents/" + note["id"], json={**note, "body": "Changed by a derived job"}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE events SET payload=payload || %s WHERE id=(SELECT max(id) FROM events WHERE kind='document.changed')", (Jsonb({"automation_origin": origin}),))
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT enabled,project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert not current["enabled"] and "Rückkopplung" in current["project_error"]


def remote_watch(peer, rust_server, monkeypatch):
    from test_project_watch_mcp import fixture
    from test_rust_api import auth
    client, user, saved, project, root, *_ = fixture(monkeypatch, peer, rust_server)
    selector = dict(kind="mcp", connection_id=saved["id"], tool=peer["watch_tool"], arguments={})
    response = rust_server.put("/api/projects/" + project + "/watch", headers=auth(client), json=dict(
        revision=0, project_revision=root["revision"], enabled=True, source_ids=[selector], quiet_start=0, quiet_end=0))
    response.raise_for_status()
    return client, user, saved, response.json()


def test_native_probe_reads_real_mcp_and_detects_change(peer, probe, rust_server, monkeypatch):
    _, _, _, row = remote_watch(peer, rust_server, monkeypatch)
    first = probe(row)
    assert len(task(first)["watch_snapshot"]["external"]) == 1
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (first,))
    assert probe(row) is None
    peer["watch"]["value"] = "changed"
    second = probe(row)
    assert second and task(second)["watch_snapshot"] != task(first)["watch_snapshot"]


@pytest.mark.parametrize("change", ["pause", "source_revision"])
def test_slow_source_does_not_block_edits_or_publish_stale_work(peer, probe, rust_server, monkeypatch, change):
    _, _, saved, row = remote_watch(peer, rust_server, monkeypatch)
    peer["block_call"] = True
    peer["call_ready"].clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(probe, row)
        try:
            assert peer["call_ready"].wait(3)
            started = time.monotonic()
            if change == "pause":
                edit("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=%s", (row["id"],))
            else:
                edit("UPDATE service_access SET revision=revision+1 WHERE id=%s", (saved["id"],))
            elapsed = time.monotonic() - started
            assert elapsed < 1, elapsed
            print("edit_while_source_is_read_seconds", round(elapsed, 4))
        finally:
            peer["call_release"].set()
        assert pending.result(timeout=5) is None
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()


def test_temporary_mcp_failure_retains_enabled_state(peer, probe, rust_server, monkeypatch):
    _, _, _, row = remote_watch(peer, rust_server, monkeypatch)
    peer["fail_call"] = True
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT enabled,revision,project_error FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert current["enabled"] and current["revision"] == row["revision"]
        assert "vorübergehend" in current["project_error"]
    peer["fail_call"] = False
    assert probe(row)


def test_native_probe_shares_live_vault_grant_and_cannot_revive_it(isolated_database, vault_storage, peer, probe, rust_server, monkeypatch):
    from test_rust_mcp_watch import vault_connection
    from test_rust_api import auth
    from test_projects import collection, save
    client, _, identity = vault_connection(peer, rust_server, monkeypatch)
    project = collection(client)["id"]
    selected = client.put("/api/services/mcp/" + identity + "/projects", json=dict(revision=1, project_ids=[project], allow_tools=True))
    selected.raise_for_status()
    renewal = rust_server.post("/api/services/mcp/" + identity + "/renew", headers=auth(client)).json()
    rust_server.post("/api/services/mcp/requests/" + renewal["id"] + "/approve", headers=auth(client), json=dict(
        origin=peer["origin"], url=peer["origin"] + "/mcp", token_secret="synthetic-mcp-secret")).raise_for_status()
    root = client.get("/api/projects/" + project).json()["project"]
    root = save(client, project, root, goal="Notice selected changes.").json()
    row = rust_server.put("/api/projects/" + project + "/watch", headers=auth(client), json=dict(
        revision=0, project_revision=root["revision"], enabled=True, quiet_start=0, quiet_end=0,
        source_ids=[dict(kind="mcp", connection_id=identity, tool="read_state", arguments={"limit": 2})]))
    row.raise_for_status()
    row = row.json()
    first = probe(row)
    assert first
    edit("UPDATE tasks SET state='completed' WHERE id=%s", (first,))
    before = peer["methods"].count("tools/call")
    rust_server.delete("/api/services/mcp/" + identity + "/grant", headers=auth(client)).raise_for_status()
    assert probe(row) is None
    assert peer["methods"].count("tools/call") == before
    with connection() as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (row["id"],)).fetchone()["enabled"]


def test_internal_job_rejects_missing_forged_expired_and_wrong_purpose(probe, rust_server):
    from server.service_access import service_cipher
    *_, row = setup_watch()
    value = dict(purpose="routine-job", operation="probe", id=row["id"], revision=row["revision"])
    cipher = service_cipher()
    path = "/api/internal/routine-job"
    assert rust_server.post(path).status_code == 403
    assert rust_server.post(path, headers={"Authorization": "Bearer forged"}).status_code == 403
    for changed in ({"purpose": "source-proposal"}, {"operation": "delete"}, {"revision": 0}, {"actor": str(uuid4())}):
        token = cipher.encrypt(json.dumps({**value, **changed}).encode()).decode()
        assert rust_server.post(path, headers={"Authorization": "Bearer " + token}).status_code == 403
    old = cipher.encrypt_at_time(json.dumps(value).encode(), int(time.time()) - 120).decode()
    assert rust_server.post(path, headers={"Authorization": "Bearer " + old}).status_code == 403
    token = cipher.encrypt(json.dumps(value).encode()).decode()
    assert rust_server.post(path, headers=[("Authorization", "Bearer " + token), ("Authorization", "Bearer " + token)]).status_code == 403
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()


@pytest.mark.parametrize("personal", [False, True])
def test_native_admission_remains_executable_and_updates_one_notification(probe, drive_tools, monkeypatch, tmp_path, personal):
    from server.task_execution import execute
    from test_project_watch import controlled_watch_model, output
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, _, _, _, note, row = setup_watch()
    if personal:
        response = client.put("/api/observations/" + str(uuid4()), json=dict(revision=0, enabled=True,
            title="Selected changes", prompt="Notice changes in the selected note.",
            source_ids=[note["id"]], quiet_start=0, quiet_end=0))
        response.raise_for_status()
        row = response.json()
    def respond(task, context, check, progress):
        check()
        assert note["body"] in context
        return output(note)
    monkeypatch.setattr("server.task_execution.respond", controlled_watch_model(respond, attention="Selected delivery date changed."))
    first = probe(row)
    execute(first)
    result = client.get("/api/tasks/" + first).json()
    assert result["state"] == "completed", result
    feed = client.get("/api/notifications/feed?view=proactive").json()["items"]
    assert len(feed) == 1 and feed[0]["task_id"] == first
    if personal:
        assert feed[0]["observation_id"] == row["id"]
    original = feed[0]["id"]
    note = client.patch("/api/documents/" + note["id"], json={**note, "body": "Lieferung am 25. Oktober."}).json()
    second = probe(row)
    execute(second)
    result = client.get("/api/tasks/" + second).json()
    assert result["state"] == "completed", result
    feed = client.get("/api/notifications/feed?view=proactive").json()["items"]
    assert len(feed) == 1 and feed[0]["id"] == original and feed[0]["task_id"] == second
    assert feed[0]["source_current"] and feed[0]["evidence"][0]["quote"] == note["body"]


def test_publication_locks_project_before_routine_like_project_editors(probe):
    _, _, project, _, _, row = setup_watch()
    def wait_for(db, query):
        deadline = time.monotonic() + 3
        while True:
            db.execute("SELECT pg_stat_clear_snapshot()")
            if db.execute(query).fetchone()["ready"]:
                break
            assert time.monotonic() < deadline, "Native job did not reach its lock boundary"
            time.sleep(.01)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("SELECT pg_advisory_lock(86249003)")
            pending = pool.submit(probe, row)
            wait_for(db, "SELECT EXISTS(SELECT 1 FROM pg_locks l JOIN pg_stat_activity a USING(pid) WHERE a.datname=current_database() AND l.locktype='advisory' AND l.objid=86249003 AND NOT l.granted) ready")
            db.execute("SELECT id FROM project_collections WHERE id=%s FOR UPDATE", (project,))
            db.execute("SELECT pg_advisory_unlock(86249003)")
            wait_for(db, "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND wait_event_type='Lock' AND query LIKE '%FROM project_collections%FOR SHARE%') ready")
            # The editor must still obtain the routine row; an inverse order would deadlock.
            db.execute("SELECT id FROM routines WHERE id=%s FOR UPDATE NOWAIT", (row["id"],))
        assert pending.result(timeout=5)


@pytest.mark.parametrize("role", [None, "reader"])
def test_revoked_project_membership_pauses_without_reading_sources(probe, role):
    from test_auth import account
    _, user, project, _, _, row = setup_watch(owner=account()[0])
    with connection() as db:
        if role is None:
            db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (project, user["id"]))
        else:
            db.execute("UPDATE project_collection_members SET role=%s WHERE project_id=%s AND user_id=%s", (role, project, user["id"]))
    assert probe(row) is None
    with connection() as db:
        current = db.execute("SELECT enabled,revision FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert not current["enabled"] and current["revision"] == row["revision"] + 1
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
