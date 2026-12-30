"""The native owner's bridge to the update service: admin only, a fixed socket contract, the shared
maintenance marker for writes and the worker, and one notice per release for active administrators."""
import hmac
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
import uuid

from psycopg.types.json import Jsonb
import pytest

from database import connection
from native_worker import apply_schema, binary, environment, step
from test_auth import account
from test_chat_meetings import livekit as livekit
from test_rust_api import rust_server as rust_server
from test_rust_mobile_push import push_settings as push_settings

ROOT = Path(__file__).resolve().parents[1]


class Updater:
    """A synthetic update service on the control socket, or with `word` on a TCP port as in a cluster; it records
    every request line."""

    def __init__(self, folder, answer, word=None):
        self.word = word
        self.seen = []
        if word is None:
            self.server = socket.socket(socket.AF_UNIX)
            self.server.bind(str(folder / "control.sock"))
        else:
            self.server = socket.socket()
            self.server.bind(("127.0.0.1", 0))
            self.address = "127.0.0.1:%d" % self.server.getsockname()[1]
        self.server.listen()
        self.answer = answer
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                peer, _ = self.server.accept()
            except OSError:
                return
            with peer, peer.makefile("rwb") as stream:
                if self.word is not None and stream.readline() != self.word.encode() + b"\n":
                    continue  # the wrong word: closed without an answer
                request = json.loads(stream.readline())
                self.seen.append(request)
                reply = self.answer(request)
                if reply is None:
                    continue  # closed without an answer, as by a service that does not know the request
                stream.write(json.dumps(reply).encode() + b"\n")
                stream.flush()

    def close(self):
        self.server.close()


@pytest.fixture
def control(monkeypatch, tmp_path_factory):
    # Leave room for the Unix socket even when the test volume has a long path.
    folder = tmp_path_factory.mktemp("updates") / "updater-api"
    folder.mkdir()
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(folder / "control.sock"))
    return folder


def admin():
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    return client, user


def test_every_route_is_admin_only(control, isolated_database):
    stranger, _ = account()
    anonymous, _ = account()
    anonymous.cookies.clear()
    for method, path, body in [("GET", "/api/server-updates", None),
                               ("POST", "/api/server-updates", {"action": "check"}),
                               ("PUT", "/api/server-updates/policy", {"mode": "automatic", "hour": 3})]:
        response = stranger.request(method, path, json=body)
        assert (response.status_code, response.json()["detail"]) == (403, "Nur für die Serververwaltung.")
        assert anonymous.request(method, path, json=body).status_code == 401


def test_unconfigured_manager_is_reported_without_a_fake_update(control, monkeypatch, isolated_database):
    monkeypatch.setenv("LUMEN_DEPLOYMENT_MANAGER", "helm")
    client, _ = admin()
    assert client.get("/api/server-updates").json() == {"available": False, "manager": "helm"}


def test_a_planning_service_requires_confirmation_even_for_an_admin(control, isolated_database):
    updater = Updater(control, lambda req: {"ok": True, "data": {"planning": True, "withheld": 42}})
    try:
        client, _ = admin()
        response = client.post("/api/server-updates", json={"action": "install", "sequence": 42})
        assert response.status_code == 409
        assert updater.seen == [{"action": "status"}]
    finally:
        updater.close()


def test_the_socket_contract_is_fixed_and_unbound_operations_are_refused(control, isolated_database):
    updater = Updater(control, lambda request: {"ok": True, "data": {"accepted": True}})
    try:
        client, _ = admin()
        for body in [{"action": "shell", "command": "id"}, {"action": "install"}, {"action": "check", "sequence": 2},
                     {"action": "install", "sequence": -1}, {"action": "install", "sequence": 0},
                     {"action": "rollback"}, {"action": "install", "sequence": True},
                     {"action": "install", "sequence": 1, "url": "https://other.test"}]:
            assert client.post("/api/server-updates", json=body).status_code == 422, body
        assert client.put("/api/server-updates/policy", json={"mode": "automatic", "hour": 24}).status_code == 422
        assert client.put("/api/server-updates/policy", json={"mode": "now", "hour": 3}).status_code == 422
        assert updater.seen == []
        assert client.post("/api/server-updates", json={"action": "install", "sequence": 42}).json() == {"accepted": True}
        assert client.put("/api/server-updates/policy", json={"mode": "automatic", "hour": 3}).status_code == 200
        assert client.get("/api/server-updates").status_code == 200
        assert updater.seen == [{"action": "status"}, {"action": "install", "sequence": 42},
                                {"action": "policy", "mode": "automatic", "hour": 3}, {"action": "status"}]
    finally:
        updater.close()


def test_daily_updates_keep_the_chosen_timezone(control, isolated_database):
    updater = Updater(control, lambda request: {"ok": True, "data": {"accepted": True}})
    try:
        client, _ = admin()
        policy = {"mode": "automatic", "hour": 3, "zone": "Asia/Kathmandu"}
        url = "/api/server-updates/policy"
        assert client.put(url, json={**policy, "zone": "Bad/Zone"}).status_code == 422
        assert client.put(url, json=policy).status_code == 200
        assert updater.seen == [{"action": "policy", **policy}]
    finally:
        updater.close()


def test_refusals_carry_the_service_text_and_a_missing_service_is_unavailable(control, isolated_database):
    client, _ = admin()
    updater = Updater(control, lambda request: {"ok": False, "error": "Already busy"})
    try:
        response = client.post("/api/server-updates", json={"action": "check"})
        assert (response.status_code, response.json()["detail"]) == (409, "Already busy")
    finally:
        updater.close()
    (control / "control.sock").unlink()
    (control / "control.sock").write_text("")  # present but not a listening socket
    response = client.post("/api/server-updates", json={"action": "check"})
    assert (response.status_code, response.json()["detail"]) == (
        503, "Updates sind gerade nicht erreichbar. Bitte später noch einmal versuchen.")


@pytest.mark.parametrize("explicit", [True, False])
def test_a_service_at_an_address_is_asked_over_tcp_after_its_word(control, monkeypatch, isolated_database, explicit):
    # In a cluster the service listens on the network. The way offers were pushed into a cluster is then off.
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.0.0.1")
    if explicit:
        word = "synthetic-word"
        monkeypatch.setenv("LUMEN_UPDATER_TOKEN", word)
    else:
        monkeypatch.delenv("LUMEN_UPDATER_TOKEN", raising=False)
        word = hmac.digest(os.environ["LUMEN_SECRET_KEY"].encode(), b"lumen-updater/v1", "sha256").hex()
    shown = {"available": True, "manager": "kubernetes", "channel": False}
    updater = Updater(control, lambda request: {"ok": True, "data": shown}, word=word)
    monkeypatch.setenv("LUMEN_UPDATER_ADDRESS", updater.address)
    try:
        client, _ = admin()
        assert client.get("/api/server-updates").json() == shown
        assert client.post("/api/server-updates", json={"action": "install", "sequence": 42}).status_code == 200
        assert client.put("/api/server-updates/policy", json={"mode": "automatic", "hour": 3}).status_code == 200
        assert updater.seen == [{"action": "status"}, {"action": "status"}, {"action": "install", "sequence": 42},
                                {"action": "policy", "mode": "automatic", "hour": 3}]
        monkeypatch.setenv("LUMEN_UPDATER_TOKEN", "another-word")
        response = client.get("/api/server-updates")
        assert (response.status_code, response.json()["detail"]) == (
            503, "Updates sind gerade nicht erreichbar. Bitte später noch einmal versuchen.")
        assert len(updater.seen) == 4
    finally:
        updater.close()


def quiet():
    """What `update-probe active` tells the update service a switch would cut off."""
    run = subprocess.run([binary(), "update-probe", "active"], env=environment(), capture_output=True, text=True,
                         check=True)
    return int(run.stdout)


def add(statement, *values):
    with connection() as db:
        db.execute(statement, values)


def test_an_update_waits_only_for_a_look_still_running(isolated_database):
    from test_rust_routine_tools import made

    with connection() as db:
        apply_schema(db)
    client, _ = admin()
    row = made(client, check_command="true")
    add("UPDATE routines SET check_pending=jsonb_build_object('since',now()) WHERE id=%s", row["id"])
    assert quiet() == 0
    add("UPDATE routines SET check_pending=jsonb_build_object('attempted',now()) WHERE id=%s", row["id"])
    assert quiet() == 1
    add("UPDATE routines SET check_pending=jsonb_build_object('attempted',now()-interval '11 minutes') WHERE id=%s", row["id"])
    assert quiet() == 0
    add("UPDATE routines SET check_pending=jsonb_build_object('sent',now()) WHERE id=%s", row["id"])
    assert quiet() == 1
    add("UPDATE routines SET check_pending=check_pending||jsonb_build_object('after',now()) WHERE id=%s", row["id"])
    assert quiet() == 0
    add("UPDATE routines SET check_pending=jsonb_build_object('sent',now()-interval '11 minutes') WHERE id=%s", row["id"])
    assert quiet() == 0


def test_quiet_counts_what_a_restart_would_cut_off_and_nothing_that_waits(control, isolated_database, monkeypatch,
                                                                        tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    with connection() as db:
        apply_schema(db)
    client, user = admin()
    who, owner = user["id"], user["data_owner"]

    def task(state):
        identity = uuid.uuid4()
        add("INSERT INTO tasks(id,data_owner,actor_id,conversation_id,title,prompt,idempotency_key,request_hash,state,"
            "generation) VALUES(%s,%s,%s,%s,'Synthetic','Synthetic',%s,'synthetic',%s,1)",
            identity, owner, who, identity, str(identity), state)
        return identity

    def handoff():
        identity = task("waiting_device")
        add("UPDATE tasks SET expires=now()+interval '1 hour' WHERE id=%s", identity)
        add("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,idempotency_key,request_hash)"
            " VALUES(%s,%s,%s,1,'server','desktop','',%s,'synthetic')", uuid.uuid4(), identity, owner, str(identity))

    entry, service, system = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    add("INSERT INTO code_library(id,owner_id,kind,title,definition) VALUES(%s,%s,'tool','Synthetic','{}')", entry, who)
    add("INSERT INTO service_access(id,user_id,title,origin,config_cipher,data_owner) "
        "VALUES(%s,%s,'Synthetic','https://service.test.invalid','-',%s)", service, who, owner)
    add("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,'Synthetic','server')",
        system, who, Jsonb({"hostname": "system.test.invalid"}))
    add("INSERT INTO vault_catalogues(user_id,scope,version_id,entries) VALUES(%s,'personal',%s,'[]')", who, uuid.uuid4())

    def code_run(value, state="running"):
        add("INSERT INTO code_block_runs(id,owner_id,entry_id,entry_revision,idempotency_key,testing,state,value) "
            "VALUES(%s,%s,%s,1,%s,false,%s,%s)", uuid.uuid4(), who, entry, uuid.uuid4().hex, state,
            Jsonb({"plan": {"version": 3, "nodes": []}, "steps": [{}], **value}))

    def upload(age, completed=False):
        identity = uuid.uuid4()
        add("INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,completed,metadata,updated) "
            "VALUES(%s,%s,%s,%s,9,1,%s,'{}',now()-make_interval(mins=>%s))", identity, who, identity, owner, completed, age)

    def backup(age):
        add("INSERT INTO devices(id,user_id,name,token_hash,backup_state,backup_seen) "
            "VALUES(%s,%s,'Synthetic',%s,'running',now()-make_interval(mins=>%s))", uuid.uuid4(), who,
            uuid.uuid4().hex, age)

    def proposal(state):
        add("INSERT INTO infrastructure_proposals(id,user_id,system_id,task_id,note_id,hash,guide,command,line,reason,"
            "state,started) VALUES(%s,%s,%s,%s,%s,%s,'x','x','x','x',%s,now())", uuid.uuid4(), who, system,
            task("completed"), uuid.uuid4(), "a" * 64, state)

    def act(state):
        add("INSERT INTO acts(id,user_id,kind,area,title,why,step,asked,state,decided) "
            "VALUES(%s,%s,'tool','files','Synthetic','[]','{}',true,%s,now())", uuid.uuid4(), who, state)

    def call(state, age=0):
        add("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,started) "
            "VALUES(%s,%s,%s,%s,1,'read','{}',%s,now()-make_interval(mins=>%s))", uuid.uuid4(), service, who, owner,
            state, age)

    def vault(state):
        add("INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason,state,started)"
            " VALUES(%s,%s,'personal',%s,'x','x','x','{}','x',%s,now())", uuid.uuid4(), who, uuid.uuid4(), state)

    def job(status):
        add("INSERT INTO procrastinate_jobs(queue_name,task_name,args,status) VALUES('synthetic','synthetic','{}',%s)",
            status)

    def recording(age, over=False):
        identity = uuid.uuid4()
        folder = tmp_path / "data" / "meeting-recordings" / str(identity)
        folder.mkdir(parents=True)
        (folder / "meta.json").write_text(json.dumps(dict(
            user=str(who), meeting=str(uuid.uuid4()), chat=str(uuid.uuid4()), name="x.webm", kind="video/webm",
            over=over)))
        (folder / str(identity)).write_bytes(b"x")
        os.utime(folder / str(identity), (time.time() - age,) * 2)

    # What waits for someone, has stopped, failed or was left behind long ago holds no update.
    for state in ("queued", "waiting_approval", "paused", "failed", "completed", "waiting_device"):
        task(state)
    handoff()  # to a computer that may be off: it can still take it over after the restart
    job("todo")
    code_run({"steps": [{"task_id": str(uuid.uuid4()), "waiting": str(uuid.uuid4()), "state": "waiting_approval"}]})
    code_run({"model_wait_until": "2999-01-01T00:00:00Z"})
    code_run({"steps": [{"until": time.time() + 3600}]})
    code_run({"plan": {"version": 1}})
    code_run({}, "waiting_approval")
    code_run({}, "paused")
    upload(60)
    upload(0, completed=True)
    backup(60)
    proposal("pending")
    act("proposed")
    call("pending")
    call("executing", age=60)
    vault("pending")
    recording(120)
    recording(0, over=True)
    assert quiet() == 0
    for number, start in enumerate([
            lambda: task("running"), lambda: task("device_running"), lambda: task("pause_requested"),
            lambda: job("doing"), lambda: code_run({}), lambda: upload(0),
            lambda: backup(0), lambda: proposal("executing"), lambda: act("executing"), lambda: call("executing"),
            lambda: vault("executing"), lambda: recording(0)], start=1):
        start()
        assert quiet() == number, number
    # The page says the same number as the update service is told.
    updater = Updater(control, lambda request: {"ok": True, "data": {"available": True, "planning": True}})
    try:
        assert client.get("/api/server-updates").json()["active"] == 12
    finally:
        updater.close()


def test_maintenance_holds_writes_but_not_reads_or_the_update_controls(control, isolated_database):
    client, _ = admin()
    (control / "maintenance").write_text("update\n")
    try:
        held = client.post("/api/notes", json={"title": "held"})
        assert (held.status_code, held.json()["detail"]) == (
            503, "Lumen installiert gerade ein Update. Bitte gleich noch einmal versuchen.")
        assert held.headers["retry-after"] == "30"
        assert held.headers["connection"] == "close"  # refused before its body was read
        assert client.get("/api/notifications").status_code == 200
        assert client.get("/api/server-updates").status_code != 503
    finally:
        (control / "maintenance").unlink()
    assert client.post("/api/notes", json={"title": "after"}).status_code != 503


def test_one_notice_per_release_for_active_administrators_only(control, isolated_database):
    status = {"candidate": {"sequence": 9, "version": "1.2"}, "current": None, "held_sequence": 9}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        _, chief = admin()
        _, former = admin()
        _, member = account()
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (former["id"],))
        socket_env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        step("updates", socket_env)
        step("updates", socket_env)  # an unchanged status wakes nobody twice
        with connection() as db:
            rows = db.execute("SELECT user_id,title,kind,attention,resolved FROM notifications "
                              "WHERE source_key='server-update:9'").fetchall()
        assert [(r["user_id"], r["title"], r["kind"], r["attention"], r["resolved"]) for r in rows] == [
            (chief["id"], "Update angehalten: 1.2", "problem", True, False)]
        assert not any(r["user_id"] in (former["id"], member["id"]) for r in rows)
        status["current"] = {"sequence": 9}
        step("updates", socket_env)
        with connection() as db:
            assert db.execute("SELECT resolved FROM notifications WHERE source_key='server-update:9'"
                              ).fetchone()["resolved"] is True
    finally:
        updater.close()


def test_a_chosen_way_back_is_not_reported_as_a_disturbance(control, isolated_database):
    status = {"candidate": {"sequence": 10, "version": "1.3"}, "current": {"sequence": 9}, "held_sequence": None}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        admin()
        socket_env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        step("updates", socket_env)
        status.update(held_sequence=10, held_by_choice=True)
        step("updates", socket_env)
        with connection() as db:
            rows = db.execute("SELECT title,kind,resolved FROM notifications "
                              "WHERE source_key='server-update:10'").fetchall()
        assert [(r["title"], r["kind"], r["resolved"]) for r in rows] == [("Neue Lumen-Version: 1.3", "message", True)]
    finally:
        updater.close()


def test_a_failed_check_does_not_promise_to_stop_an_unheld_release(control, isolated_database):
    status = {"manager": "docker", "phase": "failed", "candidate": {"sequence": 11, "version": "1.4"},
              "current": {"sequence": 10}, "held_sequence": None}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        admin()
        step("updates", {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")})
        with connection() as db:
            row = db.execute("SELECT title,body FROM notifications WHERE source_key='server-update:11'").fetchone()
        assert "nicht von selbst" not in row["body"]
        assert "angehalten" not in row["title"]
    finally:
        updater.close()


def test_a_failed_check_never_reports_the_installed_version(control, isolated_database):
    # What the compose update service says when the newest version is installed and a later check failed.
    release = {"sequence": 11, "version": "1.4"}
    status = {"manager": "docker", "phase": "ready", "candidate": release, "current": release,
              "held_sequence": None, "held_by_choice": False, "outcome": ""}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        admin()
        socket_env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        for status["phase"] in ("ready", "failed"):
            step("updates", socket_env)
        with connection() as db:
            assert db.execute("SELECT title FROM notifications WHERE source_key='server-update:11' AND NOT resolved"
                              ).fetchall() == []
    finally:
        updater.close()


def test_a_notice_ends_with_its_offer_where_nobody_brings_a_new_one(control, isolated_database):
    # A service without a channel gets its offers handed in: one that ran out is gone. With a channel the next check
    # brings it again, and the notice stays.
    release = {"sequence": 12, "version": "1.5"}
    status = {"manager": "kubernetes", "channel": True, "candidate": release, "current": None}
    updater = Updater(control, lambda request: {"ok": True, "data": status})

    def waiting():
        step("updates", {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")})
        with connection() as db:
            return len(db.execute("SELECT 1 FROM notifications WHERE source_key='server-update:12' AND NOT resolved"
                                  ).fetchall())

    try:
        admin()
        assert waiting() == 1
        status["candidate"] = None
        assert waiting() == 1
        status["channel"] = False
        assert waiting() == 0
    finally:
        updater.close()


def test_why_an_update_waits_names_no_kind_of_work():
    # More than tasks holds an update: uploads, device backups, recordings.
    said = "".join((ROOT / name).read_text() for name in
                   ("updater/src/runtime.rs", "rust/src/update_window.rs", "web/src/en.json", "docs/server-updates.md"))
    for old in ("noch Aufgaben. Die Installation", "liefen noch Aufträge", "Tasks were still running",
                "Tasks are still running", "because tasks are still running"):
        assert old not in said, old


def alive():  # what `worker --health` asks
    with connection() as db:
        return db.execute("SELECT 1 FROM service_health WHERE name='worker' AND seen>now()-interval '45 seconds'"
                          ).fetchone() is not None


def wait(condition):
    for _ in range(150):
        if condition():
            return True
        time.sleep(0.2)
    return False


def test_nothing_acts_on_its_own_while_the_marker_is_there(isolated_database, push_settings, monkeypatch, tmp_path,
                                                          request):
    # The release tool lays this marker before the new version starts and removes it when the stage opens.
    marker = tmp_path / "server-updates" / "maintenance"
    marker.parent.mkdir()
    marker.write_text("")
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(marker.with_name("control.sock")))
    request.getfixturevalue("rust_server")  # the API with its push sender
    log = tmp_path / "worker.log"

    def sending():  # the push sender holds this lock while it leads
        with connection() as db:
            if not db.execute("SELECT pg_try_advisory_lock(hashtextextended('lumen-vault-use-push',0)) AS free"
                              ).fetchone()["free"]:
                return True
            db.execute("SELECT pg_advisory_unlock(hashtextextended('lumen-vault-use-push',0))")
        return False

    with log.open("w") as out:
        worker = subprocess.Popen([str(binary()), "worker"], env=environment(), stdout=out, stderr=out)
    try:
        assert wait(alive), log.read_text()
        time.sleep(3)
        assert "ready mode=worker" not in log.read_text()
        assert not sending()
        marker.unlink()
        assert wait(lambda: "ready mode=worker" in log.read_text() and sending()), log.read_text()
    finally:
        worker.terminate()
        worker.wait(timeout=60)


def test_a_resting_worker_stops_when_told(isolated_database, monkeypatch, tmp_path):
    # It is process 1 of its container: there the signal has no effect without a handler, and the way back would wait
    # for the whole grace period. Outside a container the exit status tells the two apart.
    marker = tmp_path / "server-updates" / "maintenance"
    marker.parent.mkdir()
    marker.write_text("")
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(marker.with_name("control.sock")))
    worker = subprocess.Popen([str(binary()), "worker"], env=environment())
    try:
        assert wait(alive)
        worker.terminate()
        assert worker.wait(timeout=10) == 0
    finally:
        worker.kill()


def test_no_docker_access_and_the_api_reads_the_marker_only():
    assert "docker.sock" not in (ROOT / "compose.yaml").read_text()
    compose = (ROOT / "deploy/container/compose.yaml").read_text()
    assert "/var/run/docker.sock" not in compose.split("  code-runtime:")[0]
    assert "target: /run/lumen-updater, read_only: true" in compose
    runtime = (ROOT / "updater/src/runtime.rs").read_text()
    assert "python" not in runtime and "127.0.0.1:8000" not in runtime
    assert "update-probe" in runtime


def test_every_fixed_message_of_the_updates_page_has_an_english_text():
    # The page shows the service's status message through its translation table; one that is missing there stays German.
    english = json.loads((ROOT / "web/src/en.json").read_text())
    code = "".join((ROOT / "updater/src" / name).read_text().split("#[cfg(test)]\nmod ")[0]
                   for name in ("main.rs", "runtime.rs", "renewal.rs"))
    # From each place that sets the message to the end of its statement (semicolons inside texts do not end it),
    # and the texts that have a name.
    places = [re.match(r'(?:"(?:[^"\\]|\\.)*"|[^";])*', code[found.end():])[0]
              for found in re.finditer(r"\.phase\(|\.message =|const [A-Z_]+: &str =", code)]
    messages = {text for place in places for text in re.findall(r'"((?:[^"\\{]|\\.)*)"', place)
                if " " in text and text.endswith(".")}
    assert len(messages) > 20, messages
    assert sorted(messages - set(english)) == []


def test_the_gateway_is_never_stopped_without_a_deadline():
    # Its own grace period is endless and every open browser holds an event stream: with
    # `--timeout -1` the first real "install now" never returned.
    code = (ROOT / "updater/src/runtime.rs").read_text()
    calls = re.findall(r"\.compose\(&\[(.*?)\]\)", code, re.S)
    assert not [call for call in calls if '"-1"' in call and '"web"' in call]
    # Calls that name no service reach the gateway too: they come after its own stop.
    for call in re.finditer(r'"down",|\["stop"\]', code):
        assert "self.stop_web().await?;" in code[: call.start()].rsplit("async fn", 1)[1]
    # Only named core services go without a deadline: one that a version or the operator adds must not hold up a switch.
    assert not [call for call in calls if '"-1"' in call and not ('"worker"' in call)]


def test_one_window_is_scoped_to_an_offer_and_only_an_admin_can_book(control, isolated_database):
    with connection() as db:
        apply_schema(db)
    booking = {"action": "schedule", "offer": "a" * 64, "confirmed": True, "start": 1900000000}
    updater = Updater(control, lambda req: {"ok": True, "data": {"planning": True, "available": True}
                                           if req["action"] == "status" else {"accepted": True}})
    try:
        client, _ = admin()
        other, _ = account()
        for req in (booking, {"action": "cancel", "id": "test"}):
            assert other.post("/api/server-updates", json=req).status_code == 403
        for invalid in (dict(booking, confirmed=False), dict(booking, command="ignored"), {"action": "claim"},
                        {"action": "report"}, {"action": "offer"}, {"action": "cancel", "id": ""}):
            assert client.post("/api/server-updates", json=invalid).status_code == 422
        assert updater.seen == []
        assert client.post("/api/server-updates", json=booking).status_code == 200
        assert updater.seen == [booking]
        status = client.get("/api/server-updates").json()
        assert status["devices"] == [] and status["active"] == 0
    finally:
        updater.close()


@pytest.mark.parametrize("paired", [False, True])
def test_managed_offer_to_browser_booking_to_single_claim_and_readback(control, isolated_database, monkeypatch, paired):
    import os
    import subprocess
    import time
    from native_worker import binary
    from database import database_url

    with connection() as db:
        apply_schema(db)
    monkeypatch.setenv("LUMEN_DATA", str(control.parent / "data"))
    monkeypatch.setenv("LUMEN_DEPLOYMENT_MANAGER", "helm")
    client, _ = admin()
    path = "/api/server-updates"

    def command(action, **data):
        result = subprocess.run([binary(), "update-probe", "managed"],
                                env={**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])},
                                input=json.dumps(dict(action=action, **data)), capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def version(n):
        return dict(revision=str(n)*40, version=str(n), sequence=n, notes="", schema=n)

    pin = "a"*64
    release = dict(offer=pin, current=version(1), candidate=version(2), expires=int(time.time())+7200, returnable=False)
    if paired:
        def services(version):
            return dict(proton_mail=dict(version=version, storage=1, protocol=1),
                        proton_dav=dict(version="1.0", storage=2, protocol=1))

        release["current"]["bridges"] = services("3.1")
        release["candidate"].update(bridges=services("3.2"), revision=release["current"]["revision"], schema=1)
        release["candidate"]["bridges"]["proton_dav"]["storage"] = 3
        with pytest.raises(subprocess.CalledProcessError):
            command("offer", release=release)
        release["candidate"]["bridges"] = services("3.2")
    assert command("offer", release=release)["phase"] == "downloaded"
    if paired:
        assert client.get(path).json()["candidate"]["bridges"] == services("3.2")
    assert client.get(path).json()["offer"] == pin
    assert client.post(path, json={"action": "install", "sequence": 2}).status_code == 409
    booking = dict(action="schedule", offer=pin, confirmed=True)
    assert client.post(path, json=dict(booking, offer="b"*64)).status_code == 409
    assert client.post(path, json=booking).json()["accepted"]
    old = client.get(path).json()["plan"]
    assert client.post(path, json=dict(action="cancel", id=old["id"])).json()["accepted"]
    assert client.post(path, json=booking).json()["accepted"]
    assert client.post(path, json=dict(action="cancel", id=old["id"])).status_code == 409
    window = command("offer", release=release)["window"]
    assert window["id"] != old["id"]
    assert command("claim", offer=pin, id=old["id"])["phase"] == "scheduled"
    # The release tool refuses before it claims: the page says why, and what passes by itself keeps the booking.
    why = dict(de="Auf dem Server war noch nicht alles bereit.", en="Not everything on the server was ready yet.", wait=True)
    assert command("report", offer=pin, id=window["id"], passed=False, reason=why)["phase"] == "waiting"
    shown = client.get(path).json()
    assert (shown["phase"], shown["reason"]) == ("waiting", why) and shown["plan"]
    receipt = command("claim", offer=pin, id=window["id"])
    assert receipt["phase"] == "claimed" and receipt["window"]["id"] != old["id"]
    assert "window" not in command("claim", offer=pin, id=window["id"])
    shown = client.get(path).json()
    assert shown["busy"] and shown["reason"] is None
    assert command("report", offer=pin, id=receipt["window"]["id"], passed=True)["phase"] == "complete"
    assert client.get(path).json()["current"]["sequence"] == 2
    if paired:
        assert client.get(path).json()["current"]["bridges"] == services("3.2")
        assert client.get(path).json()["previous"]["bridges"] == services("3.1")


def test_a_cluster_offer_that_no_longer_applies_takes_its_notice_along(control, isolated_database):
    status = {"manager": "helm", "candidate": {"sequence": 11, "version": "1.4"}, "current": {"sequence": 10}}
    updater = Updater(control, lambda request: {"ok": True, "data": status})

    def notices():
        with connection() as db:
            return [(r["title"], r["resolved"]) for r in db.execute(
                "SELECT title,resolved FROM notifications WHERE source_key='server-update:11'").fetchall()]

    try:
        admin()
        socket_env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        step("updates", socket_env)
        assert notices() == [("Neue Lumen-Version: 1.4", False)]
        with connection() as db:
            body = db.execute("SELECT body FROM notifications WHERE source_key='server-update:11'").fetchone()["body"]
        assert body.endswith("Vorher sichert Lumen, was es für den Weg zurück braucht.")
        # A failed check stays a problem, also while the new version is the one that runs.
        status.update(phase="failed", current={"sequence": 11})
        step("updates", socket_env)
        assert notices() == [("Update angehalten: 1.4", False)]
        # The way back, or a version installed from elsewhere: there is no offer left to report.
        status.update(phase="recovered", candidate=None, current={"sequence": 10})
        step("updates", socket_env)
        assert notices() == [("Update angehalten: 1.4", True)]
    finally:
        updater.close()


def test_a_refused_booking_points_to_the_page_for_the_reason(control, isolated_database):
    status = {"candidate": {"sequence": 3, "version": "3"}, "phase": "missed", "last_plan": {"id": "first"},
              "reason": {"de": "Zu wenig Platz.", "en": "Not enough room."}}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        _, chief = admin()
        step("updates", {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")})
        with connection() as db:
            row, = db.execute("SELECT body FROM notifications WHERE user_id=%s AND NOT resolved", (chief["id"],)).fetchall()
        assert row["body"].endswith("Auf der Seite steht, warum.")
    finally:
        updater.close()


def test_the_release_build_tells_the_program_its_commit():
    build = (ROOT / "deploy/Dockerfile.rust").read_text().split(" AS build\n")[1].split("\nFROM ")[0]
    assert "\nARG LUMEN_SOURCE_REVISION\n" in build
    assert build.index("ARG LUMEN_SOURCE_REVISION") < build.index("cargo build")


@pytest.mark.parametrize("mode, said", [("download", ("Update nicht installiert: 3", True)),
                                        # Installed daily, Lumen tries again by itself.
                                        ("automatic", ("Neue Lumen-Version: 3", False))])
def test_expired_window_calls_for_one_new_decision(control, isolated_database, mode, said):
    status = {"candidate": {"sequence": 3, "version": "3"}, "phase": "missed", "last_plan": {"id": "first"}, "mode": mode}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        _, chief = admin()
        env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        step("updates", env)
        step("updates", env)
        with connection() as db:
            rows = db.execute("SELECT title, attention FROM notifications WHERE user_id=%s AND NOT resolved",
                              (chief["id"],)).fetchall()
            assert [(r["title"], r["attention"]) for r in rows] == [said]
    finally:
        updater.close()


def test_a_call_holds_an_update_only_while_people_are_connected(control, isolated_database, livekit):
    from test_chat import group, ok, person
    from test_chat_meetings import start
    with connection() as db:
        apply_schema(db)
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    room = "lumen-" + uuid.UUID(meeting).hex
    assert quiet() == 0  # An open meeting does not mean anyone connected.
    members = [dict(identity=anna.id, state="ACTIVE")]
    livekit.answers = {"ListRooms": {"rooms": [{"name": room}]}, "ListParticipants": {"participants": members}}
    assert quiet() == 0
    members.append(dict(identity="guest:" + str(uuid.uuid4()), state="JOINING"))
    assert quiet() == 0
    members[1]["state"] = "ACTIVE"
    assert quiet() == 1
    assert livekit.calls[-2:] == [
        ("ListRooms", {}, {"roomList": True}),
        ("ListParticipants", {"room": room}, {"room": room, "roomAdmin": True}),
    ]
    livekit.calls.clear()
    livekit.hang_once = "ListParticipants"
    began = time.monotonic()
    assert quiet() == 1
    assert time.monotonic() - began < 5
    assert [method for method, *_ in livekit.calls].count("ListParticipants") == 2
    members.append(dict(identity=ben.id, state=2))  # Protobuf's numeric ACTIVE
    assert quiet() == 1
    members[1]["state"] = "DISCONNECTED"
    assert quiet() == 1
    client, _ = admin()
    updater = Updater(control, lambda request: {"ok": True, "data": {"available": True, "planning": True}})
    try:
        assert client.get("/api/server-updates").json()["active"] == 1
    finally:
        updater.close()
    members.pop()
    assert quiet() == 0
    members.clear()
    assert quiet() == 0


@pytest.mark.parametrize("hold", ["plan", "busy", "restore"])
@pytest.mark.parametrize("phase", ["clock", "queue", "chain"])
def test_photo_work_yields_to_the_updater(control, tmp_path, monkeypatch, isolated_database, hold, phase):
    from native_worker import photo_tick, dispatch, execute
    from photo_fixtures import private_owner
    from test_automatic_photo_analysis import tasks
    from test_photos import upload, start

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    with connection() as db:
        apply_schema(db)
    for i in range(3):
        upload(client, private_owner(user), f"Photo-{i}.png")
    status = {"available": True, "busy": False, "plan": None}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    marker = control / "setup-restore"
    try:
        if phase != "clock":
            assert photo_tick()
            job, = tasks()
            if phase == "queue":
                dispatch()
        if hold == "restore":
            marker.write_text("running")
        else:
            status[hold] = {"id": "booked", "start": 0} if hold == "plan" else True

        if phase == "clock":
            assert not photo_tick() and not tasks()
        elif phase == "queue":
            assert step("drain:photo-previews")["processed"] == 0
            assert tasks()[0]["state"] == "queued"
        else:
            # Already claimed when the service asked: finish this image.
            execute(str(job["id"]))
            assert tasks()[0]["state"] == "completed"
            with connection() as db:
                assert db.execute("SELECT count(*) AS n FROM photos").fetchone()["n"] == 1
            assert not photo_tick()

        assert quiet() == 0
        marker.unlink(missing_ok=True)
        status.update(plan=None, busy=False)
        if phase == "queue":
            assert step("drain:photo-previews")["processed"] == 1
        else:
            assert photo_tick()
        manual = upload(client, private_owner(user), "By hand.png")
        started = start(client, manual)
        started.raise_for_status()
        with connection() as db:
            db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s",
                       (started.json()["id"],))
        assert quiet() == 1
    finally:
        updater.close()


@pytest.mark.parametrize("phase", ["scheduled", "downloading", "checking"])
def test_photo_work_goes_on_before_the_window_and_while_only_loading(control, tmp_path, monkeypatch,
                                                                     isolated_database, phase):
    from native_worker import photo_tick, dispatch
    from photo_fixtures import private_owner
    from test_photos import upload

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    with connection() as db:
        apply_schema(db)
    upload(client, private_owner(user), "New.png")
    # A window booked for later, and the service holding its operation only to look or load: nothing switches yet.
    later = {"id": "booked", "start": int(time.time()) + 5 * 3600}
    status = {"available": True, "phase": phase, "busy": phase != "scheduled",
              "plan": later if phase == "scheduled" else None}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        assert photo_tick()
        dispatch()
        assert step("drain:photo-previews")["processed"] == 1
    finally:
        updater.close()
