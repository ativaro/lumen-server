"""Real native worker process: SIGKILL, restart, duplicate delivery and periodic dispatch."""

from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
import os
from pathlib import Path
import socket
import subprocess
import time
from uuid import uuid4
from threading import Event
import pytest
from test_auth import account
from database import connection
import native_worker
from accounts import no_quiet


def wait_for(check, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("Worker did not reach its durable checkpoint")


@pytest.fixture
def scripted_engine():
    """The model seam for whole worker processes; request it after setting `native_worker.respond`."""
    with native_worker.scripted() as engine:
        yield engine


def test_real_queue_crash_restart_periodic_and_duplicate(isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "2")  # This contract exercises concurrent users.
    a, _ = account()
    body = dict(prompt="Synthetic pause", idempotency_key=str(uuid4()))
    response = a.post("/api/tasks", json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    task_id = str(task["id"])
    calls = []

    def respond(task, context, check, progress):
        if str(task["id"]) != task_id:
            # Every other run is answered at once: a person's report, and the periodic routine's check.
            return "Synthetic report."
        calls.append(str(task["id"]))
        Event().wait()  # This model never answers; the worker is killed during the run.

    monkeypatch.setattr(native_worker, "respond", respond)
    request.getfixturevalue("rust_server")
    engine = request.getfixturevalue("scripted_engine")

    def start():
        return native_worker.spawn(engine, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    worker = start()
    try:
        wait_for(lambda: calls)
        # Another person's task uses the second slot. (Ordering behind a running task holds per
        # conversation since a30a85c5; tests/test_worker_enqueue_db.py covers it.)
        b, _ = account()
        response = b.post(
            "/api/tasks",
            json=dict(
                prompt="Other person's report",
                kind="assistant",
                idempotency_key=str(uuid4()),
            ),
        )
        assert response.status_code == 200, response.text
        independent = response.json()
        wait_for(lambda: b.get("/api/tasks/" + independent["id"]).json()["state"] == "completed")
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
        no_quiet(a)
        response = a.post(
            "/api/routines",
            json=dict(
                name="Periodic test",
                kind="assistant",
                trigger="interval",
                interval_minutes=15,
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
        # Duplicate delivery of finished generations is fenced by the body, not by the queue.
        for identity in (task["id"], str(rows[0]["id"])):
            with connection() as db:
                native_worker.defer(db, "lumen.execute", {"task_id": identity})
        time.sleep(2.5)
        with connection() as db:
            assert db.execute("SELECT count(*) AS n FROM files").fetchone()["n"] == 2
        assert calls == [task["id"]]
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)


def test_presence_load_keeps_interactive_queue_responsive(isolated_database, tmp_path, monkeypatch, request):
    """Real queue/process, deterministic model time; ordinary routine runs as the background load, no live provider."""
    import json, statistics, hashlib
    from datetime import datetime, timedelta, timezone
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'data'))
    monkeypatch.setenv('LUMEN_JOB_CONCURRENCY','1')
    with connection() as db:
        native_worker.apply_schema(db)
    client,user=account()
    goals=[]
    for i in range(20):
        no_quiet(client)
        response=client.post('/api/routines',json={'name':f'Controlled topic {i}','kind':'assistant','prompt':'Report meaningful changes only.','trigger':'interval','interval_minutes':1440})
        response.raise_for_status();goals.append(response.json())
        client.patch('/api/routines/'+goals[-1]['id'],json={'revision':goals[-1]['revision'],'enabled':True}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()+interval '1 day' WHERE user_id=%s",(user['id'],))
        scheduled_at = db.execute("SELECT now() AS due").fetchone()["due"]
    marker=tmp_path/'model-starts.jsonl'
    def respond(task,*args):
        with marker.open('a') as f:f.write(json.dumps({'task_id':str(task['id']),'time':time.monotonic(),'background':bool(task.get('routine_id'))})+'\n')
        time.sleep(.05)
        return 'Alles bereit.'
    monkeypatch.setattr(native_worker,'respond',respond)
    request.getfixturevalue("rust_server")
    log=(tmp_path/'worker.log').open('w')
    process=native_worker.spawn(request.getfixturevalue('scripted_engine'),stdout=log,stderr=log)
    samples={};duplicate_ticks=0
    browser_runner=os.getenv('LUMEN_PRESENCE_UI_RUNNER')
    browser_process=None;api_server=None;api_thread=None;mount=None;browser_results={}
    if browser_runner:
        import socket,threading,uvicorn
        from starlette.routing import Mount
        from starlette.staticfiles import StaticFiles
        from gateway_app import app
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
                native_worker.dispatch()
                if loaded and duplicate_ticks<100:
                    with connection() as db:
                        db.execute('UPDATE routines SET next_run=%s WHERE id=ANY(%s::uuid[])',(scheduled_at, [g['id'] for g in goals[:5]]))
                    native_worker.routine_tick();duplicate_ticks+=1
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
            db.execute('UPDATE routines SET next_run=%s WHERE id=ANY(%s::uuid[])',(scheduled_at, [g['id'] for g in goals[:5]]))
        native_worker.routine_tick()
        start_browser('loaded')
        samples['loaded']=measure(30,True)
        finish_browser('loaded')
        while duplicate_ticks<100:
            with connection() as db:
                db.execute('UPDATE routines SET next_run=%s WHERE id=ANY(%s::uuid[])',(scheduled_at, [g['id'] for g in goals[:5]]))
            native_worker.routine_tick();duplicate_ticks+=1
        wait_for(lambda:sum(json.loads(line)['background'] for line in marker.read_text().splitlines())==5,30)
        with connection() as db:
            assert db.execute('SELECT count(*) n FROM tasks WHERE routine_id=ANY(%s::uuid[])',([g['id'] for g in goals],)).fetchone()['n']==5
        p95={k:sorted(v)[28] for k,v in samples.items()}
        report={'scope':'Actual PostgreSQL queue and worker; model-entry time; deterministic 50ms model; explicit 20ms dispatch checks remove poll-phase noise in both arms',
                'topics':20,'due':5,'duplicate_ticks':duplicate_ticks,'model_jobs':5,
                'samples_ms':samples,'p95_ms':p95,'method':'nearest rank, n=30 per arm','browser':browser_results}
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


def test_jobs_are_handed_out_while_the_routine_tick_hangs(isolated_database, tmp_path, monkeypatch, request):
    """The routine tick may wait long (a hanging computer, a slow source); the clock goes on beside it."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    a, _ = account()
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: "Synthetic report.")
    engine = request.getfixturevalue("scripted_engine")

    def handed_out(task):
        with connection() as db:
            row = db.execute("SELECT queued FROM outbox WHERE task_id=%s", (task,)).fetchone()
        return row is not None and row["queued"]

    with socket.socket() as silent:  # stands in for the API: takes the routine tick and never answers
        silent.bind(("127.0.0.1", 0))
        silent.listen(16)
        silent.settimeout(20)
        url = f"http://127.0.0.1:{silent.getsockname()[1]}"
        worker = native_worker.spawn({**engine, "LUMEN_VAULT_CONNECTOR_URL": url},
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with silent.accept()[0]:
                response = a.post("/api/tasks", json=dict(prompt="Report", kind="assistant", idempotency_key=str(uuid4())))
                assert response.status_code == 200, response.text
                wait_for(lambda: handed_out(response.json()["id"]))
        finally:
            worker.kill()
            worker.wait()


def ask(client, prompt):
    response = client.post("/api/tasks", json=dict(prompt=prompt, idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    return response.json()["id"]


def state(client, task):
    return client.get("/api/tasks/" + task).json()["state"]


def ended(worker):
    worker.terminate()
    try:
        worker.wait(timeout=15)
    except subprocess.TimeoutExpired:
        worker.kill()
        worker.wait(timeout=5)


def test_one_account_leaves_a_place_for_another_and_keeps_its_share_busy(isolated_database, tmp_path, monkeypatch, request):
    """Four places: one account holds three of them, however many it asks; the fourth goes to whoever asks next."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "4")
    a, _ = account()
    b, _ = account()
    asked, release = [], Event()

    def respond(task, context, check):
        asked.append(str(task["id"]))
        while not release.wait(0.1):
            check()
        return "Done."

    monkeypatch.setattr(native_worker, "respond", respond)
    request.getfixturevalue("rust_server")
    worker = native_worker.spawn(request.getfixturevalue("scripted_engine"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        hers = [ask(a, f"Hers {n}") for n in range(5)]
        wait_for(lambda: len(asked) == 3)
        time.sleep(2.5)
        assert len(asked) == 3
        theirs = ask(b, "Theirs")
        wait_for(lambda: theirs in asked)
        # A run of hers that ends lets her next one in, whichever it was.
        assert a.post(f"/api/tasks/{asked[1]}/cancel", json={}).status_code == 200
        wait_for(lambda: len(asked) == 5)
        assert asked[4] in hers
    finally:
        release.set()
        ended(worker)


@pytest.mark.parametrize("places", [3, 24])
def test_as_many_tasks_answer_at_once_as_there_are_places_and_a_cancel_stays_its_own(places, isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", str(places))
    # Two accounts in turns: one alone holds only three quarters of the places.
    (a, _), (b, _) = account(), account()
    owners, asked, release = {}, [], Event()

    def put(text):
        owner = (a, b)[len(owners) % 2]
        task = ask(owner, text)
        owners[task] = owner
        return task

    def states(tasks):
        return [state(owners[task], task) for task in tasks]

    def respond(task, context, check):
        asked.append(str(task["id"]))
        while not release.wait(0.1):
            check()
        return "Done."

    monkeypatch.setattr(native_worker, "respond", respond)
    request.getfixturevalue("rust_server")
    worker = native_worker.spawn(request.getfixturevalue("scripted_engine"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        running = [put(f"Long task {n}") for n in range(places)]
        wait_for(lambda: len(asked) == places)
        waiting = put("One task too many")
        time.sleep(2.5)  # Longer than one tick and one idle wait: it stays visibly waiting.
        assert states([waiting]) == ["queued"] and len(asked) == places
        cancelled = running.pop(1)
        assert owners[cancelled].post(f"/api/tasks/{cancelled}/cancel", json={}).status_code == 200
        wait_for(lambda: len(asked) == places + 1)  # The cancelled run's place goes to the one that waited.
        running.append(waiting)
        assert states(running) == ["running"] * places
        assert states([cancelled]) == ["cancelled"]
        release.set()
        wait_for(lambda: states(running) == ["completed"] * places)
        assert states([cancelled]) == ["cancelled"]
    finally:
        release.set()
        ended(worker)


def test_what_a_person_began_goes_before_what_lumen_began_on_its_own(isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "1")
    a, _ = account()
    order = []
    monkeypatch.setattr(native_worker, "respond", lambda task, *_: order.append(str(task["id"])) or "Done.")
    request.getfixturevalue("rust_server")
    engine = request.getfixturevalue("scripted_engine")
    # No worker yet: all four wait together. The routine came first.
    routine, by_hand, question, part = [ask(a, text) for text in ("Routine", "Started by hand", "Question", "Part")]
    with connection() as db:
        db.execute("UPDATE tasks SET asked=false WHERE id IN (%s,%s)", (routine, by_hand))
        db.execute("UPDATE tasks SET manual_run=true WHERE id=%s", (by_hand,))
        db.execute("UPDATE tasks SET asked=false,delegated_by=%s,delegated_generation=1 WHERE id=%s", (question, part))
    assert native_worker.dispatch() == 4
    with connection() as db:
        priority = {row["task"]: row["priority"] for row in db.execute("SELECT args->>'task_id' AS task,priority FROM procrastinate_jobs")}
    # A part of a run goes as its main run does. Each further one of the same person stands one lower (`clock::enqueue`).
    assert [priority[task] for task in (routine, by_hand, question, part)] == [0, 1_000_000, 999_999, 999_998]
    with connection() as db:
        # Queued as a part; detached again, so that no run waits for another while they are handed out.
        db.execute("UPDATE tasks SET delegated_by=NULL,delegated_generation=NULL WHERE id=%s", (part,))
    worker = native_worker.spawn(engine, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: state(a, routine) == "completed")
        assert [task for task in order if task != part] == [by_hand, question, routine]
    finally:
        ended(worker)


def test_learning_uses_only_the_ordinary_turn_per_question(isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "1")
    a, _ = account()
    b, _ = account()
    preferences = a.get("/api/memory/preferences").json()
    a.put("/api/memory/preferences", json={**preferences, "enabled": True, "learn": True}).raise_for_status()
    calls = []

    def respond(task, context, check):
        calls.append(str(task["id"]))
        return "Done."

    monkeypatch.setattr(native_worker, "respond", respond)
    request.getfixturevalue("rust_server")
    worker = native_worker.spawn(request.getfixturevalue("scripted_engine"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:
        first = ask(a, "I drink my tea without sugar.")
        wait_for(lambda: state(a, first) == "completed")
        second = ask(a, "I take the early train.")
        wait_for(lambda: state(a, second) == "completed")
        other = ask(b, "What is next?")
        wait_for(lambda: state(b, other) == "completed")
        assert calls == [first, second, other]
        with connection() as db:
            assert not db.execute("SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.memory.learn'").fetchall()
    finally:
        ended(worker)


def test_new_work_starts_on_its_notification_and_the_tick_still_finds_it_without_one(isolated_database, tmp_path, monkeypatch, request):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    a, _ = account()
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Done.")
    request.getfixturevalue("rust_server")
    engine = request.getfixturevalue("scripted_engine")
    clock = "hashtextextended('lumen-worker-clock',0)"
    with connection() as held:
        # This test holds the clock: no tick runs, only the notification can hand the task out.
        held.execute(f"SELECT pg_advisory_lock({clock})")
        held.commit()
        worker = native_worker.spawn(engine, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            def listening():
                with connection() as db:
                    return db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND query LIKE 'LISTEN%lumen_outbox%'").fetchone()

            wait_for(listening)
            first = ask(a, "Without a tick")
            wait_for(lambda: state(a, first) == "completed")
            # Without the notification the same work waits for the clock.
            with connection() as db:
                db.execute("DROP TRIGGER outbox_waiting ON outbox")
                db.execute("DROP TRIGGER lane_freed ON tasks")
            time.sleep(1)  # the end of the first task was still announced: that look must not find the second one
            second = ask(a, "Without a notification")
            time.sleep(2.5)
            assert state(a, second) == "queued"
            held.execute(f"SELECT pg_advisory_unlock({clock})")
            held.commit()
            wait_for(lambda: state(a, second) == "completed")
        finally:
            ended(worker)
