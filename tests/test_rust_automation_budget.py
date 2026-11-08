"""A single automatic model budget is shared by native settings and existing producers."""
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from starlette.testclient import TestClient

import test_automation_policy as cases
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def native_budget(rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url) == "/api/automation-budget":
            headers = httpx.Headers(client.headers)
            if cookie := client.cookies.get("lumen_session"):
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            return rust_server.request(method, url, headers=headers, **{
                k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")
            })
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)


def test_native_budget_matches_current_owner(rust_server):
    owner, _ = account()
    response = rust_server.get("/api/automation-budget", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json() == owner.get("/api/automation-budget").json()


def test_existing_regular_and_priority_model_reservations(native_budget):
    cases.test_shared_model_budget_reserves_due_work_and_leaves_plain_jobs_running()


def test_existing_code_wait_resumes_once(native_budget, monkeypatch):
    cases.test_code_waits_at_model_step_then_continues_once(monkeypatch)


def test_existing_last_model_slot_serializes(native_budget):
    cases.test_final_regular_slot_serializes_competing_starts()


def test_budget_concurrent_edits_share_python_lock(rust_server):
    owner, _ = account()
    stranger, _ = account()
    path = "/api/automation-budget"
    body = {"revision": 0, "daily_limit": 10}
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(rust_server.put, path, headers=auth(owner), json=body),
                pool.submit(owner.put, path, json=body)]
        assert sorted(job.result().status_code for job in jobs) == [200, 409]
    assert rust_server.get(path, headers=auth(owner)).json() == owner.get(path).json()
    assert rust_server.get(path, headers=auth(stranger)).json()["revision"] == 0
    for change in ({"revision": True}, {"revision": -1}, {"daily_limit": 0}, {"daily_limit": 4097},
                   {"daily_limit": True}, {"extra": "ignored"}):
        assert rust_server.put(path, headers=auth(owner), json={**body, **change}).status_code == 422
    assert rust_server.put(path, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json=body).status_code == 403
