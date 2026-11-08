"""Real Procrastinate process: SIGKILL, restart, duplicate delivery and periodic dispatch."""

from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from threading import Event
from test_auth import account
from server.db import connection


def wait_for(check, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("Worker did not reach its durable checkpoint")


def test_real_queue_crash_restart_periodic_and_duplicate(isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The child deliberately mocks worker.respond.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "2")  # This contract exercises concurrent users.
    a, _ = account()
    body = dict(prompt="Synthetic pause", idempotency_key=str(uuid4()))
    response = a.post("/api/tasks", json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    marker = tmp_path / "calls"
    code = """import asyncio,sys,time
from pathlib import Path
from server import worker
def respond(task,context,check,progress):
 with Path(sys.argv[1]).open('a') as f: f.write(task['id'].__str__()+'\\n')
 while True: time.sleep(1)
worker.respond=respond
asyncio.run(worker.main())
"""

    def start():
        return subprocess.Popen(
            [sys.executable, "-c", code, str(marker)],
            cwd=Path(__file__).parents[1],
            env=os.environ.copy(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    request.getfixturevalue("rust_server")
    worker = start()
    try:
        wait_for(marker.exists)
        response = a.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        queued = response.json()
        b, _ = account()
        response = b.post(
            "/api/tasks",
            json=dict(
                prompt="Other person's report",
                kind="summary",
                idempotency_key=str(uuid4()),
            ),
        )
        assert response.status_code == 200, response.text
        independent = response.json()
        wait_for(lambda: b.get("/api/tasks/" + independent["id"]).json()["state"] == "completed")
        assert a.get("/api/tasks/" + queued["id"]).json()["state"] == "queued"
        a.post("/api/tasks/" + queued["id"] + "/cancel", json={})
        worker.kill()
        worker.wait(timeout=5)
        with connection() as db:
            assert (
                db.execute(
                    "SELECT status FROM procrastinate_jobs WHERE args->>'task_id'=%s", (task["id"],)
                ).fetchone()["status"]
                == "doing"
            )
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
            # Redelivery via the actual dispatcher after a crash before outbox acknowledgment.
            db.execute("UPDATE outbox SET queued=false WHERE task_id=%s", (task["id"],))
        worker = start()
        wait_for(lambda: a.get("/api/tasks/" + task["id"]).json()["state"] == "interrupted")
        response = a.post(
            "/api/routines",
            json=dict(
                name="Periodic test",
                kind="summary",
                trigger="interval",
                interval_minutes=15,
                quiet_start=0,
                quiet_end=0,
            ),
        )
        assert response.status_code == 200, response.text
        routine = response.json()
        assert (
            a.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1}).status_code
            == 200
        )
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))

        def finished():
            with connection() as db:
                return db.execute(
                    "SELECT 1 FROM tasks WHERE routine_id=%s AND state='completed'", (routine["id"],)
                ).fetchone()

        wait_for(finished)
        with connection() as db:
            rows = db.execute(
                "SELECT id,artifact_id FROM tasks WHERE routine_id=%s", (routine["id"],)
            ).fetchall()
            assert len(rows) == 1 and rows[0]["artifact_id"]
            db.execute("UPDATE outbox SET queued=false WHERE task_id=%s", (rows[0]["id"],))
        redeliver = "from server.worker import queue,execute; import sys\nwith queue.open(): execute.defer(task_id=sys.argv[1])"
        for identity in (task["id"], str(rows[0]["id"])):
            subprocess.run(
                [sys.executable, "-c", redeliver, identity],
                env=os.environ.copy(),
                check=True,
                capture_output=True,
            )
        time.sleep(2.5)
        with connection() as db:
            assert db.execute("SELECT count(*) AS n FROM files").fetchone()["n"] == 2
        assert marker.read_text().splitlines() == [task["id"]]
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)


def test_presence_load_keeps_interactive_queue_responsive(isolated_database, tmp_path, monkeypatch, request):
    """Real queue/process, deterministic model time; fixed source delay, no live provider."""
    import json, statistics, hashlib
    from datetime import datetime, timedelta, timezone
    from server import worker, routines
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'data'))
    monkeypatch.setenv('LUMEN_JOB_CONCURRENCY','1')
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()['found']:
            db.execute(worker.queue.schema_manager.get_schema())
    client,user=account()
    note=client.post('/api/documents',json={'title':'Controlled source','body':'Unchanged source.','ai_allowed':True}).json()
    goals=[]
    for i in range(20):
        response=client.put('/api/observations/'+str(uuid4()),json={'revision':0,'enabled':True,
            'title':f'Controlled topic {i}','prompt':'Report meaningful changes only.',
            'source_ids':[note['id']],'quiet_start':0,'quiet_end':0,'timezone':'UTC'})
        response.raise_for_status();goals.append(response.json())
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()+interval '1 day' WHERE user_id=%s",(user['id'],))
    marker=tmp_path/'model-starts.jsonl';slow=tmp_path/'slow-source'
    code='''import asyncio,json,sys,time
from pathlib import Path
from server import worker
marker=Path(sys.argv[1])
def respond(task,*args):
 with marker.open('a') as f:f.write(json.dumps({'task_id':str(task['id']),'time':time.monotonic(),'background':bool(task.get('watch_snapshot'))})+'\\n')
 time.sleep(.05)
 return '{"summary":"Keine Änderung.","findings":[]}' if task.get('watch_snapshot') else (json.dumps({'action':'answer','text':'Alles bereit.'}) if task.get('_service_protocol') else 'Alles bereit.')
worker.respond=respond
asyncio.run(worker.main())
'''
    request.getfixturevalue("rust_server")
    log=(tmp_path/'worker.log').open('w')
    process=subprocess.Popen([sys.executable,'-c',code,str(marker),str(slow),goals[0]['id']],cwd=Path(__file__).parents[1],env=os.environ.copy(),stdout=log,stderr=log)
    samples={};duplicate_ticks=0
    from concurrent.futures import ThreadPoolExecutor
    source_pool=ThreadPoolExecutor(max_workers=1)
    source_ready=Event()
    def slow_source():
        with connection() as held:
            held.execute('SELECT id FROM documents WHERE id=%s FOR UPDATE',(note['id'],))
            source_ready.set()
            deadline=time.monotonic()+15
            while True:
                with connection() as probe:
                    blocked=probe.execute('SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) AS yes',(held.info.backend_pid,)).fetchone()['yes']
                if blocked:
                    break
                assert time.monotonic()<deadline,'Native source reader did not reach the row lock'
                time.sleep(.02)
            slow.write_text(str(time.monotonic()))
            time.sleep(5)
    browser_runner=os.getenv('LUMEN_PRESENCE_UI_RUNNER')
    browser_process=None;api_server=None;api_thread=None;mount=None;browser_results={}
    if browser_runner:
        import socket,threading,uvicorn
        from starlette.routing import Mount
        from starlette.staticfiles import StaticFiles
        from server.app import app
        sock=socket.socket();sock.bind(('127.0.0.1',0));origin='http://127.0.0.1:'+str(sock.getsockname()[1])
        monkeypatch.setenv('LUMEN_ORIGIN',origin);client.headers['Origin']=origin
        mount=Mount('/',app=StaticFiles(directory=Path(__file__).parents[1]/'web/dist',html=True));app.router.routes.append(mount)
        api_server=uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off'))
        api_thread=threading.Thread(target=lambda:api_server.run(sockets=[sock]),daemon=True);api_thread.start()
        wait_for(lambda:api_server.started)
    def start_browser(phase):
        nonlocal browser_process
        if not browser_runner:return
        configuration=tmp_path/'browser-account.json'
        configuration.write_text(json.dumps(dict(server=origin,email=user['email'],password='a sufficiently long test phrase',scope='isolated-db',goal_id=goals[-1]['id'],phase=phase)))
        configuration.chmod(0o600)
        label='presence-pr11-ui'+str(int(time.time()*1000000))
        browser_results[phase]={'receipt':str(Path(browser_runner).parent/(label+'.json'))}
        browser_process=subprocess.Popen(['node',browser_runner,label],env={**os.environ,'LUMEN_PRESENCE_UI_FIXTURE':str(configuration)},cwd=Path(__file__).parents[1],stdout=log,stderr=log)
    def finish_browser(phase):
        if not browser_runner:return
        assert browser_process.wait(timeout=60)==0, (tmp_path/'worker.log').read_text()[-2000:]
        report=json.loads(Path(browser_results[phase]['receipt']).read_text())
        assert report['passed'] and report['cleanup'],report.get('error')
        browser_results[phase].update(warm_p95_ms=report['warm_p95_ms'],cold_p95_ms=report['cold_p95_ms'])
    def measure(count, loaded=False):
        nonlocal duplicate_ticks
        result=[]
        for i in range(count):
            task=client.post('/api/tasks',json={'prompt':'Controlled interactive request','idempotency_key':str(uuid4())}).json()
            created=time.monotonic()
            deadline=time.monotonic()+20
            row=None
            while time.monotonic()<deadline:
                worker._dispatch_pending()
                if loaded and duplicate_ticks<100:
                    with connection() as db:
                        db.execute('UPDATE routines SET next_run=now() WHERE id=ANY(%s::uuid[])',([g['id'] for g in goals[:5]],))
                    routines.tick();duplicate_ticks+=1
                rows=[json.loads(line) for line in marker.read_text().splitlines()] if marker.exists() else []
                row=next((r for r in rows if r['task_id']==task['id']),None)
                if row:break
                time.sleep(.02)
            assert row, ('Interactive job did not reach model entry', {k:v for k,v in client.get('/api/tasks/'+task['id']).json().items() if k in ('state','error')}, (tmp_path/'worker.log').read_text()[-2000:])
            result.append(max(0,(row['time']-created)*1000))
            wait_for(lambda:client.get('/api/tasks/'+task['id']).json()['state'] in ('completed','failed','interrupted'),20)
            final=client.get('/api/tasks/'+task['id']).json()
            assert final['state']=='completed',final.get('error')
        return result
    try:
        # Warm the actual process before the frozen samples.
        measure(2)
        start_browser('quiet')
        samples['quiet']=measure(30)
        finish_browser('quiet')
        with connection() as db:
            db.execute('UPDATE routines SET next_run=now() WHERE id=ANY(%s::uuid[])',([g['id'] for g in goals[:5]],))
        delayed=source_pool.submit(slow_source)
        assert source_ready.wait(5)
        routines.tick()
        wait_for(slow.exists,15)
        start_browser('loaded')
        samples['loaded']=measure(30,True)
        finish_browser('loaded')
        delayed.result(timeout=10)
        while duplicate_ticks<100:
            with connection() as db:
                db.execute('UPDATE routines SET next_run=now() WHERE id=ANY(%s::uuid[])',([g['id'] for g in goals[:5]],))
            routines.tick();duplicate_ticks+=1
        wait_for(lambda:sum(json.loads(line)['background'] for line in marker.read_text().splitlines())==5,30)
        with connection() as db:
            assert db.execute('SELECT count(*) n FROM tasks WHERE routine_id=ANY(%s::uuid[])',([g['id'] for g in goals],)).fetchone()['n']==5
        p95={k:sorted(v)[28] for k,v in samples.items()}
        report={'scope':'Actual PostgreSQL queue and worker; model-entry time; deterministic 50ms model; explicit 20ms dispatch checks remove poll-phase noise in both arms',
                'topics':20,'due':5,'slow_source_seconds':5,'duplicate_ticks':duplicate_ticks,'model_jobs':5,
                'samples_ms':samples,'p95_ms':p95,'method':'nearest rank, n=30 per arm','source_delay_actually_started':slow.exists(),'browser':browser_results}
        if browser_runner:
            offset=(time.time()-time.monotonic())*1000
            started=float(slow.read_text())*1000+offset
            ui=json.loads(Path(browser_results['loaded']['receipt']).read_text())
            overlap=sum(started<=value<started+5000 for value in ui['warm_started_at_ms']+ui['cold_started_at_ms'])
            report['browser_operations_during_slow_source']=overlap
            assert overlap>0,'Browser did not overlap the controlled background delay'
        (tmp_path/'presence-load.json').write_text(json.dumps(report,indent=2))
        print('PRESENCE_LOAD '+json.dumps(report),flush=True)
        assert p95['loaded']<=p95['quiet']*1.1+100
    finally:
        if browser_process and browser_process.poll() is None:
            browser_process.terminate();browser_process.wait(timeout=10)
        (tmp_path/'browser-account.json').unlink(missing_ok=True)
        if api_server:
            api_server.should_exit=True;api_thread.join(timeout=10)
            app.router.routes.remove(mount);sock.close()
        process.terminate()
        try:process.wait(timeout=15)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        log.close()
        source_pool.shutdown(wait=True)


def test_observation_worker_restart_after_preparation_delivers_once(isolated_database, tmp_path, monkeypatch):
    from test_project_watch import due, output
    from test_observation_preparation import prepared_watch

    client, _, _, _, note, routine = prepared_watch(monkeypatch, tmp_path)
    first = due(routine)[0]
    marker = tmp_path / 'note-committed'
    # Crash after the note commit but before the evaluation and notification commit.
    code = """
import asyncio, json, sys, time
from pathlib import Path
from server import worker
marker = Path(sys.argv[1])
def respond(task, context, check, progress):
    check()
    if sys.argv[2] == 'recover':
        observed = json.loads(context.split('\\nService call history (data):', 1)[0])
        assert observed['existing_preparations_current'] and len(observed['existing_preparations']) == 1
        return json.dumps({'action':'answer','evaluation':json.loads(sys.argv[3])})
    if 'Vorbereitung vor Neustart' in context:
        marker.touch()
        while True:
            time.sleep(1)
    return json.dumps({'action':'tool','tool':'lumen_notes_create','arguments':{
        'title':'Vorbereitung vor Neustart','body':'Liefertermin prüfen.','collection':'Vorbereitungen'}})
worker.respond = respond
asyncio.run(worker.main())
"""
    def start(phase):
        return subprocess.Popen([sys.executable, '-c', code, str(marker), phase, output(note)],
            cwd=Path(__file__).parents[1], env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=log)

    with (tmp_path/'worker.log').open('w') as log:
        process = start('prepare')
        try:
            wait_for(marker.exists)
            original = client.get('/api/documents?collection=Vorbereitungen').json()
            assert len(original) == 1
            assert not client.get('/api/notifications/feed?view=proactive').json()['items']
            process.kill()
            process.wait(timeout=5)
            with connection() as db:
                db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (first['id'],))
                db.execute("UPDATE routines SET next_run=now() WHERE id=%s", (routine['id'],))
            process = start('recover')
            def completed_retry():
                with connection() as db:
                    return db.execute("SELECT id FROM tasks WHERE routine_id=%s AND state='completed'", (routine['id'],)).fetchone()
            wait_for(completed_retry, 30)
            tasks = due(routine)
            assert [t['state'] for t in tasks] == ['completed', 'interrupted']
            notes = client.get('/api/documents?collection=Vorbereitungen').json()
            assert [n['id'] for n in notes] == [original[0]['id']]
            notices = client.get('/api/notifications/feed?view=proactive').json()['items']
            assert len(notices) == 1 and notices[0]['task_id'] == str(tasks[0]['id'])
            assert [n['id'] for n in notices[0]['prepared']] == [original[0]['id']]
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
