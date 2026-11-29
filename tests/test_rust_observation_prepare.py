"""Observation preparations commit under the current source and human-feedback fences."""

from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
import json
import time
from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, receipt
from test_rust_api import auth, rust_server as rust_server
from test_rust_watch_jobs import probe as probe
from test_observation_preparation import prepared_watch
from database import connection
from native_tool import _run
from test_rust_mcp_watch import peer as peer
from test_rust_mail_folders import imap_server as imap_server
from accounts import no_quiet


def pending(probe, monkeypatch, tmp_path):
    client, user, project, root, note, routine = prepared_watch(monkeypatch, tmp_path)
    identity = probe(routine)
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",
            (identity,),
        ).fetchone()
    return client, user, project, root, note, routine, task


def prepare(task, call, guard, **change):
    with connection() as db:
        saved = db.execute('SELECT name,arguments FROM assistant_tool_calls WHERE id=%s', (call,)).fetchone()
    return _run(
        "routines",
        dict(operation="prepare", task=str(task["id"]), generation=task["generation"], call=str(call), feedback_guard=guard, **{**saved,**change}),
        mode="routine-jobs",
    )


def test_native_preparation_replays_one_saved_note(probe, monkeypatch, tmp_path):
    client, _, _, _, _, _, task = pending(probe, monkeypatch, tmp_path)
    call = receipt(task, "lumen_notes_create", dict(title="Vorbereitung", body="Aktuelle Zusage prüfen."))
    guard = sha256(b"[]").hexdigest()
    first = prepare(task, call, guard)
    repeated = prepare(task, call, guard)
    assert first["id"] == repeated["id"]
    assert first["created"] and not repeated["created"]
    notes = client.get("/api/documents?collection=Vorbereitungen").json()
    assert len(notes) == 1 and notes[0]["id"] == first["id"]


@pytest.mark.parametrize("change", ["source", "permission", "pause", "feedback", "lease", "generation", "destination", "name", "arguments", "receipt", "tool"])
def test_native_preparation_rejects_stale_or_mismatched_authority(probe, monkeypatch, tmp_path, change):
    client, user, project, root, note, routine, task = pending(probe, monkeypatch, tmp_path)
    arguments = dict(title="Vorbereitung", body="Aktuelle Zusage prüfen.")
    tool = "lumen_notes_create"
    if change == "destination":
        arguments["collection"] = "Nicht freigegeben"
    if change == "tool":
        tool = "lumen_notification_send"
        arguments["kind"] = "result"
    call = receipt(task, tool, arguments)
    with connection() as db:
        if change == "feedback":
            db.execute("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,evidence,next_step,task_id,feedback) VALUES(%s,%s,'changed','Rückmeldung','Erledigt','[]','Keine Aktion',%s,'done')", (routine["id"], user["data_owner"], task["id"]))
        if change == "lease":
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        if change == "generation":
            task["generation"] += 1
    if change in ("source", "permission"):
        client.patch("/api/documents/" + note["id"], json={**note, "body":"Geändert" if change=="source" else note["body"], "ai_allowed":change!="permission"}).raise_for_status()
    if change == "pause":
        client.put(f"/api/projects/{project}/watch", json=dict(revision=routine["revision"], project_revision=root["revision"], enabled=False, source_ids=routine["source_ids"])).raise_for_status()
    altered = {}
    if change == "name":
        altered["name"] = "lumen_inbox_draft"
    if change == "arguments":
        altered["arguments"] = {**arguments, "body":"Andere Aktion"}
    if change == "receipt":
        other = dict(task, id=uuid4())
    else:
        other = task
    with pytest.raises(HTTPException) as denied:
        prepare(other, call, sha256(b"[]").hexdigest(), **altered)
    assert 400 <= denied.value.status_code < 500
    with connection() as db:
        assert not db.execute("SELECT id FROM documents WHERE title='Vorbereitung'").fetchone()
        assert not db.execute("SELECT id FROM mail_drafts").fetchone()
        assert not db.execute("SELECT id FROM notifications").fetchone()


def test_parallel_preparations_commit_once(probe, monkeypatch, tmp_path):
    client, _, _, _, _, _, task = pending(probe, monkeypatch, tmp_path)
    call = receipt(task, "lumen_notes_create", dict(title="Vorbereitung", body="Einmal speichern."))
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _:prepare(task,call,sha256(b"[]").hexdigest()), range(4)))
    assert len({r["id"] for r in results}) == 1
    assert sum(r["created"] for r in results) == 1
    assert len(client.get("/api/documents?collection=Vorbereitungen").json()) == 1


def test_watched_note_cannot_bypass_the_native_service_through_the_cli(drive_tools, probe, monkeypatch, tmp_path):
    client, _, _, _, _, _, task = pending(probe, monkeypatch, tmp_path)
    call = receipt(task, "lumen_notes_create", dict(title="Vorbereitung", body="Kein zweiter Schreibweg."))
    with pytest.raises(HTTPException) as denied:
        _run("lumen_notes_create",dict(task=str(task["id"]),call=str(call),generation=task["generation"]),mode="note-create")
    assert denied.value.status_code == 403
    assert client.get("/api/documents?collection=Vorbereitungen").json() == []


def test_feedback_guard_covers_history_outside_the_model_excerpt(probe, monkeypatch, tmp_path):
    _, user, _, _, _, routine, task = pending(probe, monkeypatch, tmp_path)
    with connection() as db:
        db.execute("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,evidence,next_step,task_id,feedback,active) SELECT %s,%s,'prior-'||i,'Historie','Erledigt','[]','Keine Aktion',%s,'done',false FROM generate_series(1,1001) i", (routine["id"], user["data_owner"], task["id"]))
    context = _run("routines", dict(operation="context", task=str(task["id"]), generation=task["generation"]), mode="routine-jobs")
    assert len(context["context"]["previous_feedback"]) == 100
    with connection() as db:
        db.execute("UPDATE routine_findings SET feedback='open' WHERE routine_id=%s AND key='prior-999'", (routine["id"],))
    call = receipt(task, "lumen_notes_create", dict(title="Vorbereitung", body="Nicht erneut speichern."))
    with pytest.raises(HTTPException) as denied:
        prepare(task, call, context["feedback_guard"])
    assert denied.value.status_code == 409


@pytest.mark.parametrize("alter", ["hash", "missing_hash", "extra_body"])
def test_signed_preparation_binds_name_and_arguments(probe, monkeypatch, tmp_path, rust_server, alter):
    from service_keys import service_cipher
    _, _, _, _, _, _, task = pending(probe, monkeypatch, tmp_path)
    args = dict(title="Vorbereitung", body="Aktuelle Zusage prüfen.")
    call = receipt(task, "lumen_notes_create", args)
    payload = dict(name="lumen_notes_create", arguments=args)
    if alter == "extra_body":
        payload["user_id"] = str(uuid4())
    body = json.dumps(payload).encode()
    metadata = dict(purpose="routine-job",operation="prepare",task=str(task["id"]),generation=task["generation"],call=str(call),feedback_guard=sha256(b"[]").hexdigest(),content_sha256=sha256(body).hexdigest())
    if alter == "missing_hash":
        del metadata["content_sha256"]
    ticket = service_cipher().encrypt(json.dumps(metadata).encode()).decode()
    response = rust_server.post("/api/internal/routine-job",headers={"Authorization":"Bearer "+ticket},content=body+(b" " if alter=="hash" else b""))
    assert response.status_code == 403


@pytest.mark.parametrize("change", ["cancel", "revoke", "feedback"])
def test_slow_source_keeps_cancellation_and_revocation_available(peer, probe, monkeypatch, tmp_path, rust_server, change):
    from test_rust_watch_jobs import remote_watch
    client, user, service, routine = remote_watch(peer, rust_server, monkeypatch)
    project = client.get("/api/projects/"+routine["project_id"]).json()["project"]
    no_quiet(client)
    configured = rust_server.put("/api/projects/"+routine["project_id"]+"/watch",headers=auth(client),json=dict(revision=routine["revision"],project_revision=project["revision"],enabled=True,source_ids=routine["source_ids"],preparation={"note_collection":"Vorbereitungen"}))
    configured.raise_for_status()
    identity = probe(configured.json())
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (identity,)).fetchone()
    call = receipt(task,"lumen_notes_create",dict(title="Vorbereitung",body="Aktuelle Zusage prüfen."))
    peer["block_call"] = True
    peer["call_ready"].clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(prepare, task, call, sha256(b"[]").hexdigest())
        try:
            assert peer["call_ready"].wait(3)
            started = time.monotonic()
            with connection() as db:
                if change == "cancel":
                    db.execute("UPDATE tasks SET state='interrupted' WHERE id=%s", (task["id"],))
                elif change == "revoke":
                    db.execute("UPDATE service_access SET revoked=true,revision=revision+1 WHERE id=%s", (service["id"],))
                else:
                    db.execute("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,evidence,next_step,task_id,feedback) VALUES(%s,%s,'changed','Rückmeldung','Erledigt','[]','Keine Aktion',%s,'done')", (routine["id"], user["data_owner"], task["id"]))
            assert time.monotonic()-started < 1
        finally:
            peer["call_release"].set()
        with pytest.raises(HTTPException):
            future.result(timeout=6)
    assert client.get("/api/documents?collection=Vorbereitungen").json() == []


@pytest.mark.parametrize("change", ["metadata", "favorite"])
def test_mail_reference_change_after_read_prevents_preparation(imap_server, probe, monkeypatch, tmp_path, rust_server, change):
    from test_project_watch_inbox import fixture
    client,user,_,project,_,_,routine=fixture(monkeypatch,tmp_path,imap_server,rust_server)
    root=client.get("/api/projects/"+project).json()["project"]
    no_quiet(client)
    configured=rust_server.put("/api/projects/"+project+"/watch",headers=auth(client),json=dict(revision=routine["revision"],project_revision=root["revision"],enabled=True,source_ids=routine["source_ids"],preparation={"note_collection":"Vorbereitungen"}))
    configured.raise_for_status()
    identity=probe(configured.json())
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(identity,)).fetchone()
    source=task["watch_snapshot"]["external"][0]["entries"][0]["id"]
    observed=_run("routines",dict(operation="context",task=str(task["id"]),generation=task["generation"]),mode="routine-jobs")["context"]
    assert "reference_metadata_sha256" not in json.dumps(observed)
    call=receipt(task,"lumen_notes_create",dict(title="Vorbereitung",body="Aktueller Mailbezug."))
    key="note-receipts:"+str(user["id"])
    with connection() as db:
        blocker=db.execute("SELECT pg_backend_pid() pid,pg_advisory_lock(hashtextextended(%s,0))",(key,)).fetchone()["pid"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(prepare,task,call,sha256(b"[]").hexdigest())
            try:
                deadline=time.monotonic()+4
                while True:
                    db.execute("SELECT pg_stat_clear_snapshot()")
                    if db.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity a WHERE %s=ANY(pg_blocking_pids(a.pid))) ready",(blocker,)).fetchone()["ready"]:
                        break
                    assert time.monotonic()<deadline
                    time.sleep(.01)
                if change == "metadata":
                    db.execute("UPDATE inbox_message_states SET metadata=metadata||'{\"subject\":\"Changed during preparation\"}'::jsonb,revision=revision+1 WHERE id=%s",(source,))
                else:
                    db.execute("UPDATE inbox_message_states SET favorite=NOT favorite,revision=revision+1 WHERE id=%s",(source,))
                db.commit()
            finally:
                db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(key,))
                db.commit()
            if change == "metadata":
                with pytest.raises(HTTPException) as denied:
                    future.result(timeout=6)
                assert denied.value.status_code==409
            else:
                assert future.result(timeout=6)["created"]
    assert len(client.get("/api/documents?collection=Vorbereitungen").json()) == int(change == "favorite")
