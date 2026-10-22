"""Bounded pauses belong to the exact approved generic HTTP plan."""

import json
import time

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from server import vault_http

ORIGIN = "https://delay-fixture.example"
CONFIG = dict(origin=ORIGIN, username="synthetic-user", password="synthetic-password")


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def transport(monkeypatch):
    clock, calls = Clock(), []
    monkeypatch.setattr(vault_http, "time", clock)
    monkeypatch.setattr(vault_http.service_access, "allowed_origins", lambda: {ORIGIN})
    monkeypatch.setattr(vault_http.service_access, "resolve", lambda _: "192.0.2.1")

    def send(parsed, method, path, body, headers, **kwargs):
        calls.append((clock.monotonic(), method, path))
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(vault_http.service_access, "https_request", send)
    return clock, calls


def plan(delay=2000):
    return {"kind": "http", "requests": [
        dict(method="POST", path="/first", body={"enabled": False}),
        dict(method="POST", path="/second", body={"enabled": True}, delay_before_ms=delay),
    ]}


@pytest.mark.parametrize("delay", [-1, 10001, True, False, 1.0, "2000", None])
def test_delay_requires_bounded_strict_integer(delay):
    with pytest.raises(ValidationError):
        vault_http.Plan.model_validate(plan(delay))


def test_total_wait_bound_is_checked_before_execution():
    value = plan(5000)
    value["requests"][0]["delay_before_ms"] = 5000
    assert vault_http.Plan.model_validate(value).requests[1].delay_before_ms == 5000
    value["requests"][0]["delay_before_ms"] = 5001
    with pytest.raises(ValidationError, match="10.*000|10000"):
        vault_http.Plan.model_validate(value)


def test_zero_delay_keeps_legacy_stored_and_retry_shape():
    legacy = {"kind": "http", "requests": [dict(
        method="GET", path="/status", body=None, capture_token=None, expect=None
    )]}
    assert vault_http.Plan.model_validate(legacy).model_dump() == legacy
    explicit = json.loads(json.dumps(legacy))
    explicit["requests"][0]["delay_before_ms"] = 0
    assert vault_http.Plan.model_validate(explicit).model_dump() == legacy


def test_delay_is_published_in_the_same_self_contained_step_schema():
    delay = vault_http.STEP_SCHEMA["properties"]["delay_before_ms"]
    assert delay["type"] == "integer"
    assert delay["minimum"] == 0 and delay["maximum"] == 10000 and delay["default"] == 0
    assert "delay_before_ms" not in vault_http.STEP_SCHEMA["required"]


def test_two_second_pause_separates_requests_and_keeps_both_receipts(transport):
    clock, calls = transport
    result = vault_http.send_plan(CONFIG, plan(), lambda: None)
    assert calls == [(0.0, "POST", "/first"), (2.0, "POST", "/second")]
    assert sum(clock.waits) == 2.0 and max(clock.waits) <= 0.5
    assert "error" not in result and len(result["steps"]) == 2
    assert result["steps"][0]["data"] == result["steps"][1]["data"] == {"ok": True}


def test_zero_delay_has_no_sleep(transport):
    clock, calls = transport
    result = vault_http.send_plan(CONFIG, plan(0), lambda: None)
    assert len(calls) == 2 and clock.waits == [] and "error" not in result


@pytest.mark.parametrize("revoked_at", [0.5, 2.0])
def test_revocation_during_or_at_end_of_wait_stops_next_write(transport, revoked_at):
    clock, calls = transport

    def check():
        if clock.monotonic() >= revoked_at:
            raise HTTPException(401, "Synthetic session revoked")

    result = vault_http.send_plan(CONFIG, plan(), check)
    assert calls == [(0.0, "POST", "/first")]
    assert result["error"] == "plan_stopped" and result["uncertain"] is True
    assert result["steps"] == [dict(http_status=200, untrusted_content=True, data={"ok": True})]
    assert clock.monotonic() == revoked_at


def test_wait_counts_toward_existing_plan_budget_without_next_write(transport, monkeypatch):
    clock, calls = transport
    original = vault_http.service_access.https_request

    def send(*args, **kwargs):
        result = original(*args, **kwargs)
        clock.now = 59.0
        return result

    monkeypatch.setattr(vault_http.service_access, "https_request", send)
    result = vault_http.send_plan(CONFIG, plan(), lambda: None)
    assert calls == [(0.0, "POST", "/first")]
    assert result["error"] == "plan_stopped" and result["uncertain"] is True
    assert len(result["steps"]) == 1 and clock.monotonic() == 60.0
    assert sum(clock.waits) == 1.0


def test_two_second_pause_uses_real_monotonic_time(monkeypatch):
    monkeypatch.setattr(vault_http.service_access, "allowed_origins", lambda: {ORIGIN})
    monkeypatch.setattr(vault_http.service_access, "resolve", lambda _: "192.0.2.1")
    started = []

    def send(*args, **kwargs):
        started.append(time.monotonic())
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(vault_http.service_access, "https_request", send)
    result = vault_http.send_plan(CONFIG, plan(), lambda: None)
    assert "error" not in result and len(started) == 2
    assert started[1] - started[0] >= 2.0
