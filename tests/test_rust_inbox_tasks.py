"""Existing Inbox task contracts through native HTTP and the real object store."""
import httpx
import pytest
from starlette.testclient import TestClient
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import time

import test_inbox_tasks as cases
import test_inbox_task_automation as automations
import test_inbox_task_companions as contexts
from rust_tool_fixture import drive_tools as drive_tools
from database import connection
import object_store as storage
from test_auth import account
from test_rust_api import rust_server as rust_server
from test_inbox_tasks import inbox_target as inbox_target

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def native_tasks(inbox_target, rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url).startswith("/api/inbox/tasks"):
            headers = httpx.Headers(client.headers)
            if cookie := client.cookies.get("lumen_session"):
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            return rust_server.request(method, url, headers=headers, **{
                k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")
            })
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)
    return original


def test_existing_private_lifecycle(native_tasks, inbox_target):
    cases.test_tasks_body_external_metadata_private_and_restore(inbox_target)


def test_existing_validation_and_complete_body(native_tasks, inbox_target):
    cases.test_tasks_owner_auth_validation_and_caps(inbox_target)


def test_existing_storage_outage(native_tasks, inbox_target):
    cases.test_tasks_storage_outage_preserves_metadata_restore_and_no_fallback(inbox_target)


def test_existing_capacity_and_pending_retry(native_tasks, inbox_target):
    cases.test_tasks_unconfigured_and_full_are_bounded(inbox_target)


def test_existing_atomic_quota(native_tasks, inbox_target):
    cases.test_tasks_row_quota_counts_trash_pending_and_receipts_atomically(inbox_target)


def test_existing_integrity_and_storage_policy(native_tasks, inbox_target):
    cases.test_tasks_invalid_object_and_storage_policy_do_not_copy_body(inbox_target)


def test_existing_empty_body_and_ready_retry(native_tasks, inbox_target):
    cases.test_tasks_empty_body_is_external_and_replay_after_trash_is_metadata_only(inbox_target)


def test_existing_body_edit_and_replay(native_tasks, inbox_target):
    cases.test_edit_task_body_cas_and_replay_preserve_identity(inbox_target)


def test_task_edit_preserves_done_and_receipt_parity(native_tasks):
    owner, _ = account()
    body = {**cases.draft(), "title": "  Zoë 😀  ", "body": "\x01Ω😀" * 100}
    old = native_tasks(owner, "POST", "/api/inbox/tasks", json=body)
    assert old.status_code == 200
    assert owner.post("/api/inbox/tasks", json=body).json() == old.json()
    other = cases.create(owner, {**body, "operation_id": str(uuid4())})
    assert native_tasks(owner, "POST", "/api/inbox/tasks", json={**body, "operation_id": other["operation_id"]}).json() == other
    path = "/api/inbox/tasks/" + other["id"]
    assert owner.patch(path, json={"revision": 1, "done": True, "trashed": True}).status_code == 200
    changed = dict(operation_id=str(uuid4()), revision=2, title="Changed", body="new 😀")
    result = owner.put(path, json=changed)
    assert result.status_code == 200, result.text
    assert result.json()["done"] and result.json()["trashed"] and result.json()["revision"] == 3
    assert native_tasks(owner, "PUT", path, json=changed).json() == result.json()
    assert owner.get(path + "/content").json()["body"] == changed["body"]
    assert owner.post("/api/inbox/tasks", json={**body, "revision": None}).status_code == 422


def test_pending_retry_keeps_original_target_and_existing_object(native_tasks, inbox_target):
    target, _ = inbox_target
    owner, _ = account()
    body = cases.draft()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=9223372036854775807 WHERE id=%s", (target,))
    assert owner.post("/api/inbox/tasks", json=body).status_code == 507
    with connection() as db:
        row = db.execute("SELECT * FROM inbox_tasks").fetchone()
        assert row["state"] == "pending"
        db.execute("UPDATE storage_targets SET reserve_bytes=0 WHERE id=%s", (target,))
        db.execute("UPDATE storage_classes SET target_id='local-data' WHERE name='app_data'")
    # An independent writer reproduces an object committed before its acknowledgement was lost.
    import io
    storage.Objects(storage.target(target)).put(row["body_key"], io.BytesIO(body["body"].encode()))
    result = cases.create(owner, body)
    assert result["id"] == str(row["id"]) and result["state"] == "ready"
    assert owner.get("/api/inbox/tasks/" + result["id"] + "/content").json()["body"] == body["body"]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1


def test_existing_automation_preserves_human_task(native_tasks, inbox_target):
    automations.test_task_automation_reuses_code_and_keeps_task(inbox_target)


def test_existing_automation_permissions(native_tasks, inbox_target):
    automations.test_task_automation_checks_source_and_device_grants(inbox_target)


def test_existing_automation_name_validation(native_tasks, inbox_target):
    automations.test_task_automation_rejects_blank_name(inbox_target)


def test_existing_automation_trigger_and_single_execution(native_tasks, inbox_target):
    automations.test_task_automation_requires_automatic_trigger_and_runs_on_server(inbox_target)


def test_native_revocation_after_reservation_prevents_publication(native_tasks):
    owner, user = account()
    body = cases.draft()
    key = uuid4().int & 0x7FFFFFFF
    with connection() as db:
        db.execute(f"""CREATE FUNCTION inbox_test_write_barrier() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN PERFORM pg_advisory_lock({key}); RETURN NEW; END $$""")
        db.execute("CREATE TRIGGER inbox_test_write_barrier BEFORE INSERT ON storage_objects FOR EACH ROW EXECUTE FUNCTION inbox_test_write_barrier()")
    try:
        with connection() as held, ThreadPoolExecutor(max_workers=1) as pool:
            held.execute("SELECT pg_advisory_lock(%s)", (key,))
            future = pool.submit(owner.post, "/api/inbox/tasks", json=body)
            try:
                deadline = time.monotonic() + 2
                while True:
                    with connection() as db:
                        waiting = db.execute("SELECT 1 FROM pg_locks WHERE locktype='advisory' AND NOT granted AND objid=%s", (key,)).fetchone()
                    if waiting:
                        break
                    assert time.monotonic() < deadline, "Native writer did not reach the isolated storage barrier"
                    time.sleep(.01)
                with connection() as db:
                    db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
            finally:
                held.execute("SELECT pg_advisory_unlock(%s)", (key,))
            # The native boundary reauthenticates and returns 401 for an inactive account.
            assert future.result().status_code == 401
        with connection() as db:
            assert db.execute("SELECT state FROM inbox_tasks").fetchone()["state"] == "pending"
            assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1
            db.execute("UPDATE users SET active=true WHERE id=%s", (user["id"],))
        assert cases.create(owner, body)["state"] == "ready"
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER inbox_test_write_barrier ON storage_objects")
            db.execute("DROP FUNCTION inbox_test_write_barrier()")


def test_native_concurrent_edits_preserve_single_revision(native_tasks):
    owner, _ = account()
    row = cases.create(owner, cases.draft())
    path = "/api/inbox/tasks/" + row["id"]
    edits = [dict(operation_id=str(uuid4()), revision=1, title=title, body=title) for title in ("First", "Second")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda body: owner.put(path, json=body), edits))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json() for r in results if r.status_code == 200)
    assert winner["revision"] == 2
    assert owner.get(path + "/content").json()["body"] == winner["title"]


def test_native_task_sources_follow_completion_and_current_permissions(native_tasks, inbox_target):
    contexts.test_live_task_content_reloads_and_preserves_permissions(inbox_target)


def test_native_task_due_context_matches_tool_filters(native_tasks, inbox_target, drive_tools):
    contexts.test_due_and_search_are_server_filters(inbox_target, drive_tools)


def test_native_empty_task_context_does_not_start_model_or_notify(native_tasks, inbox_target):
    contexts.test_empty_tasks_never_start_model_or_send_notification(inbox_target)


def test_native_full_task_page_never_loads_object_bodies(native_tasks, inbox_target, monkeypatch):
    contexts.test_full_task_list_stays_bounded_and_does_not_read_bodies(inbox_target, monkeypatch)
