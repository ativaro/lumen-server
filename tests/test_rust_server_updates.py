"""The native owner's bridge to the update service: admin only, a fixed socket contract, the shared
maintenance marker for writes and the worker, and one notice per release for active administrators."""
import json
from pathlib import Path
import re
import socket
import threading

import pytest

from database import connection
from native_worker import step
from test_auth import account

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
        503, "Update-Dienst ist nicht erreichbar. Host-Einrichtung prüfen.")


def test_maintenance_holds_writes_but_not_reads_or_the_update_controls(control, isolated_database):
    client, _ = admin()
    (control / "maintenance").write_text("update\n")
    try:
        held = client.post("/api/notes", json={"title": "held"})
        assert (held.status_code, held.json()["detail"]) == (
            503, "Lumen wird aktualisiert. Bitte anschließend erneut versuchen.")
        assert held.headers["retry-after"] == "30"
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


def test_no_docker_access_and_the_api_reads_the_marker_only():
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
