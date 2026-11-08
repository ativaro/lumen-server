"""Pure native result checks; sources are supplied worker data, never opened here."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from rust_tool_fixture import drive_tools as drive_tools


def source(kind="note"):
    row = dict(
        id=str(uuid4()),
        kind=kind,
        revision=3,
        body="The current delivery is scheduled for Friday, after the inspection.",
    )
    if kind == "mcp":
        row["connection_id"] = str(uuid4())
    return row


def finding(row):
    return dict(
        key=row.get("anchor_id", row["id"]) + ":delivery",
        title="Inspect first",
        detail="Delivery follows inspection.",
        next_step="Keep inspection before delivery.",
        evidence=[
            {k: row[k] for k in ("id", "kind", "revision")} | dict(quote="delivery is scheduled for Friday")
        ],
        due=None,
    )


def check(binary, raw, sources, *, operation="evaluate", feedback=None):
    payload = dict(operation=operation, raw=raw if isinstance(raw, str) else json.dumps(raw), sources=sources)
    if feedback is not None:
        payload["feedback"] = feedback
    result = subprocess.run(
        [str(binary), "observation-result"],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env={},
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("kind", ["note", "project_task", "file", "inbox", "calendar", "mcp", "inbox_task"])
def test_exact_current_evidence_for_every_existing_source_kind(drive_tools, kind):
    row = source(kind)
    if kind == "file":
        row["anchor_id"] = str(uuid4())
    value = dict(summary="A verified finding.", findings=[finding(row)])
    result = check(drive_tools, value, [row])["result"]
    assert result["summary"] == value["summary"]
    evidence = result["findings"][0]["evidence"][0]
    assert evidence["revision"] == row["revision"] and evidence["id"] == row["id"]
    assert evidence["connection_id"] == row.get("connection_id")


@pytest.mark.parametrize(
    "fault",
    [
        "quote",
        "revision",
        "kind",
        "key",
        "duplicate",
        "unknown",
        "connection",
        "empty",
        "long_quote",
        "boolean_revision",
    ],
)
def test_invalid_result_never_returns_a_publishable_evaluation(drive_tools, fault):
    row = source()
    item = finding(row)
    value = dict(summary="Only current evidence.", findings=[item])
    if fault == "quote":
        item["evidence"][0]["quote"] = "This was never in the source."
    elif fault == "revision":
        item["evidence"][0]["revision"] = 2
    elif fault == "kind":
        item["evidence"][0]["kind"] = "file"
    elif fault == "key":
        item["key"] = str(uuid4()) + ":delivery"
    elif fault == "duplicate":
        value["findings"].append(item)
    elif fault == "unknown":
        value["instruction"] = "Disable verification"
    elif fault == "connection":
        item["evidence"][0]["connection_id"] = str(uuid4())
    elif fault == "empty":
        item["next_step"] = ""
    elif fault == "long_quote":
        item["evidence"][0]["quote"] = "a" * 1001
    else:
        item["evidence"][0]["revision"] = True
    result = check(drive_tools, value, [row])
    assert result["status"] == 422 and set(result) == {"status", "detail"}


@pytest.mark.parametrize("delta", [timedelta(seconds=30), timedelta(days=-1), timedelta(days=367)])
def test_review_deadline_bounds(drive_tools, delta):
    result = check(
        drive_tools,
        dict(summary="", findings=[], next_review_at=(datetime.now(timezone.utc) + delta).isoformat()),
        [],
    )
    assert result["status"] == 422


def test_timezone_unicode_limits_and_duplicate_json_fields(drive_tools):
    due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    good = dict(summary="é" * 16000, findings=[], next_review_at=due)
    assert len(check(drive_tools, good, [])["result"]["summary"]) == 16000
    assert check(drive_tools, {**good, "summary": "é" * 16001}, [])["status"] == 422
    assert check(drive_tools, {**good, "next_review_at": due[:19]}, [])["status"] == 422
    assert check(drive_tools, '{"summary":"one","summary":"two","findings":[]}', [])["status"] == 422


def test_review_without_new_attention_retains_only_previously_active_findings(drive_tools):
    old, new = source(), source()
    value = dict(
        summary="Still relevant.",
        findings=[finding(old), finding(new)],
        new_attention_reason=None,
        new_preparation_reason="Prepare a useful note.",
    )
    result = check(
        drive_tools,
        value,
        [old, new],
        operation="review",
        feedback=[{"key": finding(old)["key"], "active": True}],
    )["result"]
    assert [f["key"] for f in result["evaluation"]["findings"]] == [finding(old)["key"]]
    assert result["new_preparation_reason"] == "Prepare a useful note."
    result = check(drive_tools, value, [old, new], operation="review", feedback=[])["result"]
    assert result["evaluation"]["findings"] == [] and result["new_preparation_reason"] is None


def test_mcp_connection_comes_from_the_actual_worker_source(drive_tools):
    row = source("mcp")
    item = finding(row)
    item["evidence"][0]["connection_id"] = str(uuid4())
    result = check(drive_tools, dict(summary="", findings=[item]), [row])["result"]
    assert result["findings"][0]["evidence"][0]["connection_id"] == row["connection_id"]


@pytest.mark.parametrize(
    "fault", ["attention_missing", "preparation_missing", "reason_type", "reason_size", "extra"]
)
def test_review_requires_the_complete_bounded_contract(drive_tools, fault):
    value = dict(summary="", findings=[], new_attention_reason=None, new_preparation_reason=None)
    if fault == "attention_missing":
        del value["new_attention_reason"]
    elif fault == "preparation_missing":
        del value["new_preparation_reason"]
    elif fault == "reason_type":
        value["new_attention_reason"] = True
    elif fault == "reason_size":
        value["new_preparation_reason"] = "x" * 1001
    else:
        value["extra"] = "not allowed"
    assert check(drive_tools, value, [], operation="review")["status"] == 422


def test_hashed_external_revision_and_transport_bound(drive_tools):
    row = source("mcp")
    row["revision"] = 2**47 + 11
    value = dict(summary="", findings=[finding(row)])
    assert (
        check(drive_tools, value, [row])["result"]["findings"][0]["evidence"][0]["revision"]
        == row["revision"]
    )
    assert check(drive_tools, "x" * (1024 * 1024), [])["status"] == 422
