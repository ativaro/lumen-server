"""Worker context comes from current native observation authority, never caller-supplied sources."""

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from test_rust_watch_jobs import probe as probe
from test_rust_observation_completion import pending
from server.db import connection
from server.rust_tools import _run


def context(task, **extra):
    return _run(
        "routines",
        dict(operation="context", task=str(task["id"]), generation=task["generation"], **extra),
        mode="routine-jobs",
    )


def test_native_context_contains_only_current_sources(probe):
    _, _, project, note, _, task = pending(probe)
    result = context(task)
    observed = result["context"]
    assert observed["project"][0]["id"] == project
    assert observed["sources"][0]["body"] == note["body"]
    assert observed["previous_feedback"] == []
    assert observed["observation_time"]
    assert observed["scheduled_review_at"] is None
    from hashlib import sha256
    assert result["feedback_guard"] == sha256(b"[]").hexdigest()
    assert "sources_changed" not in observed


@pytest.mark.parametrize("fault", ["generation", "lease", "state", "revision", "paused", "revoke", "source", "inactive"])
def test_context_rechecks_current_authority(probe, fault):
    _, user, _, note, routine, task = pending(probe)
    with connection() as db:
        if fault == "generation":
            task["generation"] += 1
        elif fault == "lease":
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        elif fault == "state":
            db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
        elif fault == "revision":
            db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (routine["id"],))
        elif fault == "paused":
            db.execute("UPDATE routines SET enabled=false WHERE id=%s", (routine["id"],))
        elif fault == "revoke":
            db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
        elif fault == "source":
            db.execute("UPDATE documents SET body='Changed',revision=revision+1 WHERE id=%s", (note["id"],))
        else:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    with pytest.raises(HTTPException):
        context(task)


@pytest.mark.parametrize("extra", [{"id": "00000000-0000-0000-0000-000000000001"}, {"content_sha256": "0" * 64}, {"now": "2026-11-08T00:00:00Z"}])
def test_context_ticket_rejects_unrelated_authority(probe, extra):
    *_, task = pending(probe)
    with pytest.raises(HTTPException) as error:
        context(task, **extra)
    assert error.value.status_code == 403
