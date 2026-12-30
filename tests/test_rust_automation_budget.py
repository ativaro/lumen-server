"""A single automatic model budget is shared by native settings and existing producers."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools

import test_automation_policy as cases
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_native_budget_matches_current_reservations(rust_server):
    owner, user = account()
    response = rust_server.get("/api/automation-budget", headers=auth(owner))
    assert response.status_code == 200, response.text
    from automation_policy_oracle import budget_status
    from database import connection
    with connection() as db:
        assert response.json() == budget_status(db, user["id"])


def test_the_run_of_a_task_is_found_by_its_key(rust_server):
    """Else the budget reads every task of the server for each run of the day, and gives up after five seconds."""
    from database import connection
    _, user = account()
    with connection(user["id"]) as db:  # as the program asks: under row security
        db.execute("SET LOCAL enable_seqscan=off")
        plan = db.execute("EXPLAIN SELECT r.id FROM tasks t JOIN tasks r ON r.id=lumen_root(t.id) "
                          "WHERE t.actor_id=lumen_uid()").fetchall()
    text = "\n".join(row["QUERY PLAN"] for row in plan)
    assert "Index Cond: (id = lumen_root(t.id))" in text, text


def test_existing_model_reservations(rust_server):
    cases.test_shared_model_budget_counts_automatic_runs()


def test_existing_code_wait_resumes_once(rust_server, monkeypatch):
    cases.test_code_waits_at_model_step_then_continues_once(monkeypatch)


def test_existing_last_model_slot_serializes(rust_server):
    cases.test_final_regular_slot_serializes_competing_starts()


def test_budget_concurrent_edits_have_one_revision_winner(rust_server):
    owner, _ = account()
    stranger, _ = account()
    path = "/api/automation-budget"
    body = {"revision": 0, "limit": 10 * 5_000_000}
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(rust_server.put, path, headers=auth(owner), json=body),
                pool.submit(owner.put, path, json=body)]
        assert sorted(job.result().status_code for job in jobs) == [200, 409]
    current = rust_server.get(path, headers=auth(owner)).json()
    assert current["revision"] == 1 and current["limit"] == 50_000_000
    assert current["remaining"] == 50_000_000
    assert rust_server.get(path, headers=auth(stranger)).json()["revision"] == 0
    for change in ({"revision": True}, {"revision": -1}, {"limit": 0}, {"limit": 10**12 + 1},
                   {"limit": True}, {"extra": "ignored"}):
        assert rust_server.put(path, headers=auth(owner), json={**body, **change}).status_code == 422
    assert rust_server.put(path, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json=body).status_code == 403
