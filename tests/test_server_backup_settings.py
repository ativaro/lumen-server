"""Two disjoint browser authorities, with setup recovery restricted to Docker."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from threading import Event
from pathlib import Path
import tempfile
import time

import pytest
from database import connection
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_rust_api import auth
from test_rust_server_updates import Updater, admin
from native_worker import step

ADMIN = "/api/server-backup"
RESTORE = "/api/auth/restore"
ORIGIN = {"Origin": "http://testserver"}
ACTIONS = ["host_key", "check", "add", "inspect", "credentials", "reconnect", "sheet", "run", "cancel", "policy", "confirm", "remove"]
SETUP = ["availability", "host_key", "list", "details", "restore"]


@pytest.fixture
def service(monkeypatch):
    with tempfile.TemporaryDirectory() as root:
        folder = Path(root)
        monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(folder / "control.sock"))

        def answer(req):
            assert req["action"] == "backup"
            action = req["request"]["action"]
            if action == "restore":
                (folder / "setup-restore").write_text("running")
            return {
                "ok": True,
                "data": {"key": "only-for-print"} if action == "sheet" else {"available": True},
            }

        fake = Updater(folder, answer)
        try:
            yield fake
        finally:
            fake.close()


def test_listing_releases_setup_while_waiting_for_storage(isolated_database, service, rust_server):
    entered, finish = Event(), Event()
    answer = service.answer

    def slow(req):
        entered.set()
        finish.wait(25)
        return answer(req)

    service.answer = slow
    with ThreadPoolExecutor() as pool:
        body = dict(token=os.environ["LUMEN_SETUP_TOKEN"], action="list")
        pending = pool.submit(rust_server.post, RESTORE, json=body, headers=ORIGIN)
        try:
            assert entered.wait(10)
            with connection() as db:
                assert db.execute("SELECT pg_try_advisory_xact_lock(86249002) AS free").fetchone()["free"]
                assert not db.execute(
                    "SELECT 1 FROM pg_stat_activity WHERE datname=current_database() "
                    "AND state='idle in transaction' AND query LIKE '%EXISTS(SELECT FROM users)%'"
                ).fetchone()
        finally:
            finish.set()
        assert pending.result().status_code == 200


def test_setup_requires_the_unused_link_and_holds_off_account_creation(
    isolated_database, service, rust_server
):
    token = os.environ["LUMEN_SETUP_TOKEN"]
    for action in SETUP:
        body = dict(token=token, action=action)
        assert rust_server.post(RESTORE, json=body).status_code == 403
        assert rust_server.post(RESTORE, json={**body, "token": "wrong"}, headers=ORIGIN).status_code == 403
        assert (
            rust_server.post(
                RESTORE, json=body, headers={**ORIGIN, "Authorization": "Bearer device"}
            ).status_code
            == 403
        )
    for action in set(ACTIONS) - set(SETUP):
        assert (
            rust_server.post(RESTORE, json=dict(token=token, action=action), headers=ORIGIN).status_code
            == 422
        )
    assert not service.seen
    for action in SETUP:
        response = rust_server.post(RESTORE, json=dict(token=token, action=action), headers=ORIGIN)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert service.seen[-1]["request"] == {"action": action}


def test_account_creation_waits_for_actual_restore_acceptance(isolated_database, service, rust_server):
    token = os.environ["LUMEN_SETUP_TOKEN"]
    setup = dict(token=token, email="owner@local.invalid", name="Owner", password="test user passphrase only")
    entered, finish = Event(), Event()
    answer = service.answer

    def accepting(req):
        entered.set()
        finish.wait(20)
        return answer(req)

    service.answer = accepting
    with ThreadPoolExecutor(max_workers=2) as pool:
        restore = pool.submit(rust_server.post, RESTORE, json=dict(token=token, action="restore"), headers=ORIGIN)
        try:
            assert entered.wait(10)
            owner = pool.submit(rust_server.post, "/api/auth/setup", json=setup, headers=ORIGIN)
            with connection() as db:
                deadline = time.monotonic() + 10
                while not db.execute(
                    "SELECT 1 FROM pg_locks WHERE locktype='advisory' AND objid=86249002 AND NOT granted "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database())"
                ).fetchone():
                    assert not owner.done() and time.monotonic() < deadline
                    time.sleep(0.02)
        finally:
            finish.set()
        assert restore.result().status_code == 200
        assert owner.result().status_code == 409
    with connection() as db:
        assert not db.execute("SELECT 1 FROM users").fetchone()


def test_only_browser_admin_can_manage_and_only_post_returns_sheet(isolated_database, service, rust_server):
    admin, person, device, _ = paired_mobile()
    ordinary, _ = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (person["id"],))
    token = os.environ["LUMEN_SETUP_TOKEN"]
    for action in SETUP:
        body = dict(action=action, token=token)
        assert rust_server.post(RESTORE, json=body, headers=ORIGIN).status_code == 409
        for client in [admin, ordinary, device]:
            assert rust_server.post(RESTORE, json=body, headers=auth(client)).status_code == 403
        if action not in ACTIONS:
            assert rust_server.post(ADMIN, json=body, headers=auth(admin)).status_code == 422
    for headers, expected in [(ORIGIN, 401), (auth(ordinary), 403), (auth(device), 403)]:
        assert rust_server.get(ADMIN, headers=headers).status_code == expected
        for action in ACTIONS:
            assert rust_server.post(ADMIN, json=dict(action=action), headers=headers).status_code == expected
    for action in ACTIONS:
        for change in [{"Origin": "https://foreign.invalid"}, {"X-Lumen-CSRF": ""}]:
            assert (
                rust_server.post(
                    ADMIN, json=dict(action=action), headers={**auth(admin), **change}
                ).status_code
                == 403
            )
    assert not service.seen
    result = rust_server.get(ADMIN + "?action=sheet", headers=auth(admin))
    assert result.json() == {"available": True} and service.seen[-1]["request"] == {"action": "status"}
    for action in ACTIONS:
        response = rust_server.post(ADMIN, json=dict(action=action), headers=auth(admin))
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert ("only-for-print" in response.text) == (action == "sheet")
    # A Docker installation whose update service is down: the page says so instead of "not yet".
    rust_server.rust_env["LUMEN_UPDATER_SOCKET"] += ".absent"
    rust_server.rust_restart()
    assert rust_server.get(ADMIN, headers=auth(admin)).json() == {"available": False, "waiting": True}
    assert rust_server.post(ADMIN, json={"action": "sheet"}, headers=auth(admin)).status_code == 503
    rust_server.rust_env["LUMEN_DEPLOYMENT_MANAGER"] = "helm"
    rust_server.rust_restart()
    assert rust_server.get(ADMIN, headers=auth(admin)).json() == {"available": False}
    assert rust_server.post(ADMIN, json={"action": "sheet"}, headers=auth(admin)).status_code == 503


def test_the_application_says_whether_there_are_storage_locations(isolated_database, service, rust_server):
    owner, _ = admin()
    known = {"available": True, "targets": [], "storage_locations": None}
    service.answer = lambda req: {"ok": True, "data": dict(known)}
    add = {"action": "add", "locations": True}

    def said():
        answers = [
            rust_server.get(ADMIN, headers=auth(owner)),
            rust_server.post(ADMIN, json=add, headers=auth(owner)),
        ]
        assert [a.status_code for a in answers] == [200, 200]
        return [a.json()["storage_locations"] for a in answers]

    # What this server keeps itself is no storage location.
    assert said() == [False, False]
    assert service.seen[-1]["request"] == add
    with connection() as db:
        db.execute(
            "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at) "
            "VALUES('nas','NAS','filesystem','sealed',now())"
        )
    assert said() == [True, True]
    # One a restore brought back holds its files on this server.
    with connection() as db:
        db.execute("UPDATE storage_targets SET config_cipher='held:'||config_cipher WHERE id='nas'")
    assert said() == [False, False]
    # An update service from before does not know the switch: nothing is added to what it answers.
    service.answer = lambda req: {"ok": True, "data": {"available": True, "targets": []}}
    assert rust_server.get(ADMIN, headers=auth(owner)).json() == {"available": True, "targets": []}


# A destination on a device of one's own carries its kind in the name.
@pytest.mark.parametrize("kind", ["", ".sftp", ".smb"])
def test_removing_the_last_destination_resolves_its_notice(isolated_database, tmp_path, kind):
    admin()
    env = {"LUMEN_UPDATER_SOCKET": str(tmp_path / "control.sock")}
    notice = tmp_path / ("backup-" + "a" * 64 + kind + ".json")
    notice.write_text('{"name":"test","enabled":true,"failed":true}')
    query = "SELECT 1 FROM notifications WHERE source_key LIKE 'server-backup:%' AND NOT resolved"
    step("updates", env)
    with connection() as db:
        assert db.execute(query).fetchone()
    notice.unlink()
    step("updates", env)
    with connection() as db:
        assert not db.execute(query).fetchone()


def test_the_vault_documents_promise_external_files_only_with_the_switch():
    root = Path(__file__).resolve().parents[1]
    switch = json.loads((root / "web/src/en.json").read_text())["Dateien aus Speicherorten mitsichern"]
    for name in ("vault-sync.md", "vault-web.md"):
        assert f"**{switch}**" in " ".join((root / "docs" / name).read_text().split()), name


def test_cluster_backup_and_offline_warning_without_setup_restore(isolated_database, tmp_path, rust_server):
    row = {"id": "a"*64, "name": "Test", "enabled": True, "failed": True, "missing": ["x"*300_000]}
    def reply(request):
        if request["action"] == "backup":
            return {"ok": True, "data": {"available": True, "cluster": True, "targets": [row]}}
        return {"ok": True, "data": {"available": True, "manager": "kubernetes"}}
    updater = Updater(tmp_path, reply, "synthetic")
    env = {"LUMEN_UPDATER_ADDRESS": updater.address, "LUMEN_UPDATER_TOKEN": "synthetic",
           "LUMEN_DEPLOYMENT_MANAGER": "helm", "LUMEN_UPDATER_SOCKET": str(tmp_path / "control.sock")}
    try:
        rust_server.rust_env.update(env)
        rust_server.rust_restart()
        for action in SETUP:
            body = dict(token=os.environ["LUMEN_SETUP_TOKEN"], action=action)
            result = rust_server.post(RESTORE, json=body, headers=ORIGIN)
            if action == "availability":
                assert result.json() == {"available": False}
            else:
                assert result.status_code == 422
        assert not updater.seen
        owner, _ = admin()
        assert rust_server.get(ADMIN, headers=auth(owner)).json()["available"]
        cancel = {"action": "cancel", "revision": 1, "id": row["id"]}
        assert rust_server.post(ADMIN, json=cancel, headers=auth(owner)).status_code == 200
        step("updates", env)
        cached = tmp_path / ("backup-" + row["id"] + ".json")
        assert json.loads(cached.read_text())["failed"]
        assert "missing" not in cached.read_text()
        step("updates", dict(env, LUMEN_UPDATER_TOKEN="wrong"))
        with connection() as db:
            assert db.execute("SELECT 1 FROM notifications WHERE source_key LIKE 'server-backup:%:offline' AND NOT resolved").fetchone()
        row.clear()
        updater.answer = lambda request: {"ok": True, "data": {"available": True, "cluster": True, "targets": []}}
        step("updates", env)
        assert not cached.exists()
        rust_server.rust_env["LUMEN_UPDATER_TOKEN"] = "wrong"
        rust_server.rust_restart()
        offline = rust_server.get(ADMIN, headers=auth(owner)).json()
        assert offline == {"available": False, "waiting": True, "cluster": True}
    finally:
        updater.close()
