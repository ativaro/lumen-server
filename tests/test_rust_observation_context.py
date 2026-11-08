"""Worker context comes from current native observation authority, never caller-supplied sources."""

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from test_rust_watch_jobs import probe as probe
from test_rust_mcp_watch import peer as peer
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


def test_native_check_reuses_stored_source_authority(probe):
    *_, task = pending(probe)
    assert _run("routines",dict(operation="check",task=str(task["id"]),generation=task["generation"]),mode="routine-jobs")=={"current":True}


@pytest.mark.parametrize("fault", ["generation", "lease", "state", "revision", "paused", "revoke", "source", "inactive"])
@pytest.mark.parametrize("operation", ["context", "check"])
def test_context_rechecks_current_authority(probe, fault, operation):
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
        _run("routines",dict(operation=operation,task=str(task["id"]),generation=task["generation"]),mode="routine-jobs")


@pytest.mark.parametrize("extra", [{"id": "00000000-0000-0000-0000-000000000001"}, {"content_sha256": "0" * 64}, {"now": "2026-11-08T00:00:00Z"}])
@pytest.mark.parametrize("operation", ["context", "check"])
def test_context_ticket_rejects_unrelated_authority(probe, extra, operation):
    *_, task = pending(probe)
    with pytest.raises(HTTPException) as error:
        _run("routines",dict(operation=operation,task=str(task["id"]),generation=task["generation"],**extra),mode="routine-jobs")
    assert error.value.status_code == 403


def test_check_revalidates_mcp_authority_without_fetching_again(peer, probe, monkeypatch, rust_server):
    from test_rust_watch_jobs import remote_watch
    _, _, service, routine = remote_watch(peer,rust_server,monkeypatch)
    identity = probe(routine)
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",(identity,)).fetchone()
    calls=len(peer["watch_calls"])
    peer["fail_call"]=True
    request=dict(operation="check",task=str(task["id"]),generation=task["generation"])
    assert _run("routines",request,mode="routine-jobs")=={"current":True}
    with connection() as db:
        db.execute("UPDATE service_access SET revoked=true,revision=revision+1 WHERE id=%s",(service["id"],))
    with pytest.raises(HTTPException):
        _run("routines",request,mode="routine-jobs")
    assert len(peer["watch_calls"])==calls
