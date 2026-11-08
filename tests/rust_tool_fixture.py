"""Exercise the actual native dispatcher with a persisted task and tool receipt."""
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from server import assistant_tools
from server.db import connection
from test_rust_access import rust_test_database_url


@pytest.fixture
def drive_tools(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1':
        target = Path('/usr/local/bin/lumen-backend')
        assert target.is_file() and os.access(target, os.X_OK)
    else:
        subprocess.run(
            ["cargo", "build", "--locked", "--quiet", "--manifest-path", str(root / "rust/Cargo.toml")],
            check=True,
            timeout=180,
        )
        target = Path(os.environ.get("CARGO_TARGET_DIR", root / "rust/target")) / "debug/lumen-backend"
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(target))
    return target


@pytest.fixture(autouse=True)
def native_routines(isolated_database, drive_tools, monkeypatch, request):
    import sys
    from threading import Lock
    from server import rust_tools
    monkeypatch.setenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python"))
    monkeypatch.setenv("LUMEN_READER_WORKER", str(Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py"))
    for name in ("peer", "imap_server"):
        if name in request.fixturenames:
            request.getfixturevalue(name)
    from server.worker import _dispatch_queue
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') present").fetchone()["present"]:
            db.execute(_dispatch_queue.schema_manager.get_schema())
    original = rust_tools._run
    lock = Lock()
    started = False
    def run(name, invocation, *, mode="tool"):
        nonlocal started
        if mode == "routine-jobs" or name in ("lumen_project_watch_propose", "lumen_observation_propose"):
            with lock:
                if not started:
                    request.getfixturevalue("rust_server")
                    started = True
        return original(name, invocation, mode=mode)
    monkeypatch.setattr(rust_tools, "_run", run)


def finish_routine_jobs(routine_id=None):
    """Run stored source jobs through their registered callback in the isolated test database."""
    from server.worker import capture_watch
    with connection() as db:
        rows = db.execute("SELECT id,args FROM procrastinate_jobs WHERE task_name='lumen.watch.capture' AND status='todo' AND (%s::text IS NULL OR args->>'routine_id'=%s) ORDER BY id", (str(routine_id) if routine_id else None, str(routine_id) if routine_id else None)).fetchall()
    results = []
    for row in rows:
        results.append(capture_watch(**row['args']))
        with connection() as db:
            db.execute("UPDATE procrastinate_jobs SET status='succeeded' WHERE id=%s", (row['id'],))
    return results


def running(client, user, device=None, destination=None):
    response = client.post(
        "/api/tasks", json=dict(prompt="Synthetic file tool contract", idempotency_key=str(uuid4()))
    )
    response.raise_for_status()
    identity = response.json()["id"]
    with connection(user["id"]) as db:
        return db.execute(
            "UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes',tool_device_id=%s,data_owner=%s WHERE id=%s RETURNING *",
            (device, destination or user["data_owner"], identity),
        ).fetchone()


def receipt(task, name, arguments):
    identity = uuid4()
    with connection(task["actor_id"]) as db:
        db.execute(
            "INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,%s,%s)",
            (identity, task["id"], task["data_owner"], task["actor_id"], name, Jsonb(arguments)),
        )
    return identity


def invoke(task, name, arguments):
    return assistant_tools.invoke(task, name, arguments, receipt(task, name, arguments))


def persist_document_task(task):
    """Old source fixtures now use a persisted running task and confirmed attachment snapshots."""
    with connection(task['actor_id']) as db:
        db.execute("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,title,prompt,idempotency_key,request_hash,state,generation,lease_until) VALUES(%s,%s,%s,%s,'Document fixture','Read fixture',%s,'synthetic','running',%s,now()+interval '3 minutes') ON CONFLICT(id) DO NOTHING",
            (task['id'],task['data_owner'],task['actor_id'],task.get('conversation_id',task['id']),str(task['id']),task['generation']))
        db.execute('UPDATE tasks SET attachments=%s,tool_device_id=%s WHERE id=%s',
            (Jsonb(task.get('attachments',[])),task.get('tool_device_id'),task['id']))
    return task


def document_invoke(task, name, arguments, call_id=None):
    persist_document_task(task)
    call_id=call_id or uuid4()
    with connection(task['actor_id']) as db:
        db.execute('INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,%s,%s)',
            (call_id,task['id'],task['data_owner'],task['actor_id'],name,Jsonb(arguments)))
    return assistant_tools.invoke(task,name,arguments,call_id)


@pytest.fixture
def document_barrier(monkeypatch,tmp_path):
    import sys
    original=Path(__file__).resolve().parents[1]/'server/resource_portion_worker.py'
    started,release=tmp_path/'started',tmp_path/'release'
    worker=tmp_path/'owned-tool-reader-barrier.py'
    worker.write_text('from pathlib import Path\nimport time,runpy\n'
        'Path('+repr(str(started))+').write_text("ready")\n'
        'while not Path('+repr(str(release))+').exists(): time.sleep(.01)\n'
        'runpy.run_path('+repr(str(original))+',run_name="__main__")\n')
    monkeypatch.setenv('LUMEN_READER_PYTHON',str(Path(sys.prefix)/'bin/python'))
    monkeypatch.setenv('LUMEN_READER_WORKER',str(worker))
    return started,release


def invoke_project_tool(task, name, arguments, call_id):
    """Give planning tests a real receipt/lease without leaving model history."""
    from datetime import datetime, timedelta, timezone
    from psycopg.types.json import Jsonb
    with connection() as db:
        original=db.execute('SELECT state,lease_until FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert original['state'] in ('queued','running')
        if original['state']=='queued':
            db.execute("UPDATE tasks SET state='running',lease_until=%s WHERE id=%s",(datetime.now(timezone.utc)+timedelta(minutes=2),task['id']))
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,%s,%s)",(call_id,task['id'],task['data_owner'],task['actor_id'],name,Jsonb(arguments)))
    try:
        return assistant_tools.invoke(task,name,arguments,call_id)
    finally:
        with connection() as db:
            db.execute('DELETE FROM assistant_tool_calls WHERE id=%s',(call_id,))
            if original['state']=='queued':
                db.execute("UPDATE tasks SET state='queued',lease_until=%s WHERE id=%s AND state='running'",(original['lease_until'],task['id']))


def invoke_project_read(task, arguments, call_id):
    return invoke_project_tool(task, 'lumen_project_read', arguments, call_id)


def invoke_project_source(task, arguments, call_id):
    return invoke_project_tool(task, 'lumen_project_source_read', arguments, call_id)


@pytest.fixture(autouse=True)
def native_artifact_route(monkeypatch, request):
    """Keep existing consumer scenarios on the installed native opening endpoint."""
    import re
    from fastapi.testclient import TestClient

    original = TestClient.request
    native = None

    def route(self, method, url, **kwargs):
        nonlocal native
        if method.upper() != 'POST' or not re.fullmatch(r'/api/devices/[0-9a-f-]+/open-artifact', str(url)):
            return original(self, method, url, **kwargs)
        if native is None:
            native = request.getfixturevalue('rust_server')
        headers = dict(self.headers)
        if self.cookies.get('lumen_session'):
            headers['Cookie'] = 'lumen_session=' + self.cookies.get('lumen_session')
        headers.update(kwargs.get('headers') or {})
        return native.post(str(url), headers=headers, json=kwargs.get('json'))

    monkeypatch.setattr(TestClient, 'request', route)
