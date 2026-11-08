"""Actual native wait keeps timing and cancellation independent of database locks."""

from concurrent.futures import ThreadPoolExecutor
import time
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from server import assistant_tools as tools
from server.db import connection
from test_auth import account
from test_native_tools import running


@pytest.mark.parametrize(
    "seconds", [-0.01, 30.01, True, False, "2", None, float("nan"), float("inf"), -float("inf")]
)
def test_wait_rejects_nonfinite_unbounded_or_coerced_input(seconds):
    with pytest.raises(ValidationError):
        tools.TOOLS["lumen_wait"]["model"].model_validate(dict(seconds=seconds))


def test_wait_uses_only_the_existing_mobile_task_grant_and_rechecks_revocation(monkeypatch):
    from server import code_native_tools, devices, mobile_devices, project_chat
    from server.data_ownership import DataOwner

    assert mobile_devices.tool_areas("lumen_wait") == ("tasks",)
    monkeypatch.setattr(code_native_tools, "scope", lambda *a: None)
    monkeypatch.setattr(project_chat, "guard", lambda *a: None)
    monkeypatch.setattr(tools, "access", lambda *a: None)
    grants, checked = {"tasks"}, []

    def require(user, area):
        checked.append(area)
        if area not in grants:
            raise HTTPException(403, "Synthetic revoked mobile task grant")

    monkeypatch.setattr(devices, "require", require)
    user = dict(id=uuid4(), device_id=uuid4(), device_kind="mobile")
    task = dict(actor_id=user["id"], data_owner=DataOwner(user["id"]))
    tools.permitted(task, tools.TOOLS["lumen_wait"], user)
    assert checked == ["tasks"]
    grants.clear()
    with pytest.raises(HTTPException):
        tools.permitted(task, tools.TOOLS["lumen_wait"], user)


@pytest.mark.parametrize("seconds", [0, 0.02, 0.3])
def test_native_wait_never_finishes_before_requested_duration(isolated_database, seconds):
    owner, user = account()
    task = running(owner, user)
    started = time.monotonic()
    result = tools.invoke(task, "lumen_wait", {"seconds": seconds}, uuid4())
    assert time.monotonic() - started >= seconds
    assert result["requested_seconds"] == seconds and result["elapsed_seconds"] >= seconds
    assert result["elapsed_seconds"] < seconds + 1


@pytest.mark.parametrize("change", ["cancel", "generation", "expired", "device"])
def test_native_wait_releases_locks_and_rechecks_live_authority(isolated_database, change):
    owner, user = account()
    task = running(owner, user)
    device = owner.post("/api/devices", json={"name": "Wait test", "capabilities": ["tasks"]}).json()
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device["id"], task["id"])
        ).fetchone()
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(tools.invoke, task, "lumen_wait", {"seconds": 2}, uuid4())
        time.sleep(0.25)
        started = time.monotonic()
        with connection() as db:
            if change == "cancel":
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
            elif change == "generation":
                db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
            elif change == "expired":
                db.execute(
                    "UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],)
                )
            else:
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
        assert time.monotonic() - started < 1
        with pytest.raises(HTTPException) as failure:
            waiting.result(timeout=2)
    assert failure.value.status_code in (403, 409)


def test_native_task_list_uses_current_task_audience(isolated_database):
    owner, user = account()
    other, person = account()
    task = running(owner, user)
    foreign = running(other, person)
    result = tools.invoke(task, "lumen_tasks_list", {}, uuid4())
    assert str(task["id"]) in {r["id"] for r in result}
    assert str(foreign["id"]) not in {r["id"] for r in result}
    assert all(set(row) == {"id", "title", "state", "kind", "created", "updated"} for row in result)


def test_native_wait_rechecks_mobile_task_area(isolated_database):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    owner, user, mobile, device = paired_mobile()
    grants(owner, device, ["tasks"])
    task = running(owner, user)
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device, task["id"])
        ).fetchone()
    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(tools.invoke, task, "lumen_wait", {"seconds": 2}, uuid4())
        time.sleep(0.25)
        grants(owner, device, [])
        with pytest.raises(HTTPException) as failure:
            waiting.result(timeout=2)
    assert failure.value.status_code == 403
