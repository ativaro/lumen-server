"""The native owner's bridge to the update service: admin only, a fixed socket contract, the shared
maintenance marker for writes and the worker, and one notice per release for active administrators."""
import json
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

import pytest

from database import connection
from native_worker import apply_schema, binary, environment, step
from test_auth import account
from test_rust_api import rust_server as rust_server
from test_rust_mobile_push import push_settings as push_settings

ROOT = Path(__file__).resolve().parents[1]


class Updater:
    """A synthetic update service on the control socket; it records every request line."""

    def __init__(self, folder, answer):
        self.path = folder / "control.sock"
        self.seen = []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(self.path))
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
                request = json.loads(stream.readline())
                self.seen.append(request)
                stream.write(json.dumps(self.answer(request)).encode() + b"\n")
                stream.flush()

    def close(self):
        self.server.close()


@pytest.fixture
def control(monkeypatch, tmp_path):
    folder = tmp_path / "updater-api"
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
        assert updater.seen == [{"action": "install", "sequence": 42},
                                {"action": "policy", "mode": "automatic", "hour": 3}, {"action": "status"}]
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


def test_expired_window_calls_for_one_new_decision(control, isolated_database):
    status = {"candidate": {"sequence": 3, "version": "3"}, "phase": "missed", "last_plan": {"id": "first"}}
    updater = Updater(control, lambda request: {"ok": True, "data": status})
    try:
        _, chief = admin()
        env = {"LUMEN_UPDATER_SOCKET": str(control / "control.sock")}
        step("updates", env)
        step("updates", env)
        with connection() as db:
            rows = db.execute("SELECT title, attention FROM notifications WHERE user_id=%s AND NOT resolved",
                              (chief["id"],)).fetchall()
            assert [(r["title"], r["attention"]) for r in rows] == [("Update nicht installiert: 3", True)]
    finally:
        updater.close()
