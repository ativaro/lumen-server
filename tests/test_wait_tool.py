"""A generic bounded wait uses the existing task/permission guards, never a shell."""

from contextlib import contextmanager
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from server import assistant_tools as tools, code_app_access, service_tasks


@pytest.fixture
def allowed(monkeypatch):
    state = SimpleNamespace(active=0, guards=0, permissions=0, workflow_checks=0,
                            cancelled=False, denied=False, workflow_revoked=False)
    task = dict(id=uuid4(), actor_id=uuid4(), workspace_id=uuid4(), generation=7)

    @contextmanager
    def connection(actor):
        assert actor == task["actor_id"]
        state.active += 1
        try:
            yield state
        finally:
            state.active -= 1

    def guard(db, identity, user, generation, states):
        assert db is state and state.active == 1
        assert identity == task["id"] and generation == 7 and states == ("running",)
        assert user["id"] == task["actor_id"]
        state.guards += 1
        if state.cancelled:
            raise HTTPException(409, "Synthetic cancelled or expired task")

    def permitted(bound, spec, user):
        assert state.active == 0 and bound is task
        assert spec is tools.TOOLS["lumen_wait"] and user["id"] == task["actor_id"]
        state.permissions += 1
        if state.denied:
            raise HTTPException(403, "Synthetic revoked permission")

    def workflow_guard(db, identity, *, hold_task):
        assert db is state and state.active == 1 and identity == task["id"]
        assert hold_task is False
        state.workflow_checks += 1
        if state.workflow_revoked:
            raise HTTPException(403, "Synthetic revoked Code workflow")
        return True

    monkeypatch.setattr(tools, "connection", connection)
    monkeypatch.setattr(service_tasks, "guard", guard)
    monkeypatch.setattr(code_app_access, "tool_guard", workflow_guard)
    monkeypatch.setattr(tools, "principal", lambda bound: dict(id=bound["actor_id"]))
    monkeypatch.setattr(tools, "permitted", permitted)
    return task, state


class Clock:
    def __init__(self, state):
        self.state = state
        self.now = 1.0
        self.sleeps = []
        self.after_sleep = lambda: None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert self.state.active == 0, "The wait must not retain a database transaction"
        assert 0 < seconds <= 0.25
        self.sleeps.append(seconds)
        self.now += seconds
        self.after_sleep()


@pytest.mark.parametrize("seconds", [-0.01, 30.01, True, False, "2", None, float("nan"), float("inf"), -float("inf")])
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


@pytest.mark.parametrize("seconds", [0, 0.05, 2, 30])
def test_wait_is_monotonic_measured_and_rechecks_between_bounded_sleeps(allowed, monkeypatch, seconds):
    task, state = allowed
    clock = Clock(state)
    monkeypatch.setattr(tools, "time", clock)
    spec = tools.TOOLS["lumen_wait"]
    args = spec["model"].model_validate(dict(seconds=seconds)).model_dump()
    result = spec["fn"](task, dict(id=task["actor_id"]), uuid4(), **args)
    assert result["requested_seconds"] == seconds
    assert result["elapsed_seconds"] >= seconds
    assert result["elapsed_seconds"] == pytest.approx(sum(clock.sleeps))
    assert state.guards == state.permissions == state.workflow_checks == len(clock.sleeps) + 1
    assert state.active == 0
    assert spec["capability"] == "tasks" and not spec["writes"]
    schema = spec["model"].model_json_schema()
    assert set(schema["properties"]) == {"seconds"} and schema["additionalProperties"] is False


@pytest.mark.parametrize("change", ["cancelled", "denied", "workflow_revoked"])
def test_wait_stops_on_next_check_after_cancellation_or_permission_revocation(allowed, monkeypatch, change):
    task, state = allowed
    clock = Clock(state)
    clock.after_sleep = lambda: setattr(state, change, True)
    monkeypatch.setattr(tools, "time", clock)
    with pytest.raises(HTTPException) as failure:
        tools.TOOLS["lumen_wait"]["fn"](task, dict(id=task["actor_id"]), uuid4(), seconds=2)
    assert failure.value.status_code == (409 if change == "cancelled" else 403)
    assert clock.sleeps == [0.25] and state.active == 0


def test_real_invoke_path_never_keeps_the_code_authority_transaction_during_sleep(allowed, monkeypatch):
    from server import db

    task, state = allowed
    task["tool_device_id"] = uuid4()
    clock = Clock(state)
    monkeypatch.setattr(tools, "time", clock)
    monkeypatch.setattr(db, "connection", tools.connection)
    monkeypatch.setattr(code_app_access, "device", lambda *a: {})
    result = tools.invoke(task, "lumen_wait", dict(seconds=0.5), uuid4())
    assert result["elapsed_seconds"] >= 0.5
    assert clock.sleeps == [0.25, 0.25] and state.active == 0
    assert state.guards == state.workflow_checks == 3


def test_wait_never_returns_before_real_requested_minimum(allowed):
    task, _ = allowed
    started = time.monotonic()
    result = tools.TOOLS["lumen_wait"]["fn"](task, dict(id=task["actor_id"]), uuid4(), seconds=0.02)
    assert time.monotonic() - started >= 0.02
    assert result["elapsed_seconds"] >= 0.02
