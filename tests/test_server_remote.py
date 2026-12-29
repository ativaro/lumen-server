"""The admin page reconciles only addresses it registered through the update service."""
from urllib.parse import urlsplit
import httpx
import json
import pytest
import socket
import subprocess
from native_worker import binary

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_server_updates import Updater, admin

HOME = "https://home.invalid:18443"
AWAY = "https://lumen.example.ts.net"
PATH = "/api/server-remote"


@pytest.fixture
def remote(isolated_database, rust_server, tmp_path):
    row = dict(id="tailscale", revision=0, state="off", bytes=63942099, address="", retained=False,
               management="", registration=None)
    def request(body):
        if body.get("action") != "remote":
            return {"ok": False}
        cmd = body["request"]
        if cmd["op"] == "register":
            row["registration"] = cmd["registration"]
        if cmd["op"] == "disable":
            row.update(state="off", revision=row["revision"]+1)
        return {"ok": True, "data": {"providers": [row], "cluster": False}}

    service = Updater(tmp_path, request, "synthetic")
    rust_server.rust_env.update(LUMEN_ORIGIN=HOME, LUMEN_UPDATER_ADDRESS=service.address, LUMEN_UPDATER_TOKEN="synthetic")
    rust_server.rust_restart()
    try:
        yield rust_server, service, row
    finally:
        service.close()


def call(api, who, op="sync", here=HOME, headers=None, **body):
    return api.post(PATH, json=dict(op=op, **body), headers={
        **auth(who), "Host": urlsplit(here).netloc, "Origin": here, **(headers or {})})


def test_only_a_browser_admin_on_the_open_https_origin_can_start(remote):
    api, service, row = remote
    owner, _ = admin()
    member, _ = account()
    args = dict(op="enable", provider="tailscale", revision=0, key="one-use-test-value")
    assert call(api, member, **args).status_code == 403
    assert call(api, owner, headers={"X-Lumen-CSRF": "bad"}, **args).status_code == 403
    assert call(api, owner, headers={"Host":"other.invalid"}, **args).status_code == 403
    assert call(api, owner, image="evil.invalid/image", **args).status_code == 422
    assert call(api, owner, op="register", registration=None).status_code == 422
    assert not service.seen
    row["key"] = args["key"]
    result = call(api, owner, **args)
    assert result.status_code == 200 and args["key"] not in result.text
    assert service.seen[-1]["request"]["key"] == args["key"]
    api.rust_env.update(LUMEN_ORIGIN="http://testserver")
    api.rust_restart()
    service.seen.clear()
    assert call(api, owner, here="http://testserver").json()["https"] is False
    assert call(api, owner, here="http://testserver", **args).status_code == 422
    assert not service.seen


def test_the_administration_does_not_wait_while_the_page_waits_for_the_update_service(remote):
    api, service, row = remote
    owner, _ = admin()
    answer, invited = service.answer, []

    def meanwhile(body):
        try:
            invited.append(api.post("/api/people/invitations", timeout=5, headers={
                **auth(owner), "Host": urlsplit(HOME).netloc, "Origin": HOME}).status_code)
        except httpx.TimeoutException:
            invited.append("waited")
        return answer(body)

    service.answer = meanwhile
    assert call(api, owner).status_code == 200
    assert invited == [200]


def test_rights_lost_while_the_update_service_answers_stop_the_page(remote):
    api, service, row = remote
    owner, user = admin()
    row.update(address=AWAY, revision=1, state="online")
    answer = service.answer

    def revoked(body):
        with connection() as db:
            db.execute("UPDATE users SET admin=false WHERE id=%s", (user["id"],))
        return answer(body)

    service.answer = revoked
    assert call(api, owner).status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM server_addresses").fetchone()["n"] == 0
    assert row["registration"] is None
    owner, user = admin()
    service.seen.clear()
    assert call(api, owner, "disable", provider="tailscale", revision=1).status_code == 403
    assert [body["request"]["op"] for body in service.seen] == ["sync"]


def test_a_status_read_before_another_page_registered_does_not_take_that_back(remote):
    api, service, row = remote
    owner, _ = admin()
    row.update(address=AWAY, revision=1, state="online",
               registration={"address": "https://old.example.ts.net", "created": 1})
    answer, others = service.answer, {"address": AWAY, "created": 2}

    def overtaken(body):
        if body["request"]["op"] != "sync":
            return answer(body)
        read = json.loads(json.dumps(answer(body)))
        # Another page reconciled meanwhile: it added the address and told the service.
        with connection() as db:
            db.execute("INSERT INTO server_addresses(address) VALUES (%s)", (AWAY,))
        row["registration"] = others
        return read

    service.answer = overtaken
    assert call(api, owner).status_code == 200
    assert row["registration"] == others


def test_registration_uses_the_existing_list_and_removes_its_own_row_only(remote):
    api, service, row = remote
    owner, _ = admin()
    row.update(address=AWAY, revision=1, state="online")
    for _ in range(2):
        answer = call(api, owner)
        assert answer.status_code == 200 and answer.json()["providers"][0]["address"] == AWAY
    assert row["registration"]["address"] == AWAY
    assert api.get("/api/internal/server-addresses/certificate", params={"domain":urlsplit(AWAY).hostname}).status_code == 204
    assert call(api, owner, "disable", AWAY, provider="tailscale", revision=1).status_code == 409
    assert row["state"] == "online"
    row["state"] = "offline"
    assert call(api, owner).status_code == 200
    assert call(api, owner, "disable", provider="tailscale", revision=1).status_code == 200
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM server_addresses").fetchone()["n"] == 0
        db.execute("INSERT INTO server_addresses(address) VALUES (%s)", (AWAY,))
    row.update(state="online", revision=3)
    assert call(api, owner).status_code == 200
    assert not row["registration"]
    assert call(api, owner, "disable", provider="tailscale", revision=3).status_code == 200
    assert api.get("/api/internal/server-addresses/certificate", params={"domain":urlsplit(AWAY).hostname}).status_code == 204


def test_a_rejected_name_does_not_block_switching_off(remote):
    api, service, row = remote
    owner, _ = admin()
    row.update(address="https://192.0.2.3", revision=1, state="online")
    result = call(api, owner)
    assert result.status_code == 200
    assert result.json()["providers"][0]["state"] == "address"
    assert row["registration"] is None
    assert call(api, owner, "disable", provider="tailscale", revision=1).status_code == 200


def test_shared_installation_domain_can_still_be_switched_off_from_home(remote):
    api, service, row = remote
    owner, _ = admin()
    row.update(id="netbird", address=HOME, revision=1, state="online")
    assert call(api, owner).json()["installation"] == HOME
    assert row["registration"] is None
    assert call(api, owner, "disable", provider="netbird", revision=1).status_code == 200
    addresses = api.get("/api/server-addresses", headers=auth(owner)).json()
    assert addresses["main"] == HOME and addresses["addresses"] == [HOME]


def test_remote_setup_and_service_errors_survive_the_admin_bridge(remote):
    api, service, row = remote
    owner, _ = admin()
    row.update(state="failed", https_required=True, download=False, retained=True)
    seen = call(api, owner).json()["providers"][0]
    assert seen["https_required"] and seen["download"] is False
    service.answer = lambda _: {"ok": False, "error": "Ungültige Verwaltungsadresse."}
    refused = call(api, owner, "enable", provider="netbird", revision=0, key="synthetic")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Ungültige Verwaltungsadresse."
    api.rust_env.pop("LUMEN_UPDATER_ADDRESS")
    api.rust_env.update(LUMEN_DEPLOYMENT_MANAGER="docker", LUMEN_UPDATER_SOCKET="/no-such-socket")
    api.rust_restart()
    assert call(api, owner).json() == {"available": False, "https": True, "cluster": False}
    api.rust_env.update(LUMEN_DEPLOYMENT_MANAGER="helm")
    api.rust_restart()
    assert call(api, owner).json() == {"available": False, "https": True, "cluster": True}


def test_a_silent_update_service_is_not_reported_as_missing(remote, tmp_path):
    api, service, row = remote
    owner, _ = admin()
    waiting = "Der Update-Dienst antwortet gerade nicht. Die Seite versucht es weiter."
    # In a cluster: nothing answers at its address.
    api.rust_env.update(LUMEN_UPDATER_ADDRESS="127.0.0.1:1")
    api.rust_restart()
    answer = call(api, owner)
    assert (answer.status_code, answer.json().get("detail")) == (503, waiting)
    # On Docker: the socket of a service that is renewing itself stays where it was.
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(tmp_path / "left.sock"))
    left.close()
    api.rust_env.pop("LUMEN_UPDATER_ADDRESS")
    api.rust_env.update(LUMEN_DEPLOYMENT_MANAGER="docker", LUMEN_UPDATER_SOCKET=str(tmp_path / "left.sock"))
    api.rust_restart()
    answer = call(api, owner)
    assert (answer.status_code, answer.json().get("detail")) == (503, waiting)


def test_an_update_service_left_over_from_before_the_update_is_named(remote, tmp_path):
    api, service, row = remote
    owner, _ = admin()
    state = {"phase": "complete"}

    def old(body):
        # Like a service from before this version: it closes on what it does not know.
        return {"ok": True, "data": state} if body["action"] == "status" else None

    service.answer = old
    answer = call(api, owner)
    assert answer.json() == {"available": False, "outdated": True, "https": True, "cluster": True}, answer.text
    waiting = "Der Update-Dienst antwortet gerade nicht. Die Seite versucht es weiter."
    # About to be replaced, or one that knows private access and is only slow with it.
    for passing in ({"phase": "opening"}, {"phase": "renewing"}, {"phase": "complete", "remote": True}):
        state.clear()
        state.update(passing)
        answer = call(api, owner)
        assert (answer.status_code, answer.json().get("detail")) == (503, waiting), passing
    state.clear()
    state.update(phase="complete")
    socketed = Updater(tmp_path, old)
    api.rust_env.pop("LUMEN_UPDATER_ADDRESS")
    api.rust_env.update(LUMEN_DEPLOYMENT_MANAGER="docker", LUMEN_UPDATER_SOCKET=str(tmp_path / "control.sock"))
    try:
        api.rust_restart()
        assert call(api, owner).json() == {"available": False, "outdated": True, "https": True, "cluster": False}
    finally:
        socketed.close()


def test_health_probe_identifies_releases_with_private_access(isolated_database, rust_server):
    probe = subprocess.run([binary(), "update-probe", "health"], env=rust_server.rust_env,
                           capture_output=True, text=True, check=True, timeout=20)
    assert "server-remote" in probe.stdout.split()
