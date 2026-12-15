"""A real admin session and the separate device adapter. systemctl only sees synthetic units."""
import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

from accounts import create_user, new_session
from database import connection


@pytest.fixture
def backup_control(tmp_path, monkeypatch):
    root = tmp_path / "control"
    (root / "requests").mkdir(parents=True)
    monkeypatch.setenv("LUMEN_SERVER_BACKUP_CONTROL", str(root))
    return root


def test_admin_starts_existing_full_service_once(backup_control, rust_server, tmp_path):
    route = "/api/server-backup"
    def session(admin):
        with connection() as db:
            person = create_user(f"{uuid4()}@test.invalid", "Test", "something synthetic", admin=admin, db=db)
            token, csrf = new_session(db, person["id"])
        return {"Cookie": f"lumen_session={token}", "Origin": "http://testserver", "X-Lumen-CSRF": csrf}

    admin, guest = session(True), session(False)
    assert rust_server.get(route).status_code == 401
    assert rust_server.get(route, headers=guest).status_code == 403
    assert rust_server.get(route, headers=admin).status_code == 503
    systemctl = tmp_path / "systemctl"
    systemctl.write_text("""#!/bin/sh
case "$*" in
  '--user show '*'daily.timer'|'--user show '*'full.timer')
    printf 'LoadState=loaded\nActiveState=active\nNextElapseUSecRealtime=@1900000000\n' ;;
  '--user show '*'daily.service')
    printf 'LoadState=loaded\nType=oneshot\nActiveState=inactive\nResult=success\nExecMainExitTimestamp=@1800000000\n' ;;
  '--user show '*'full.service')
    printf 'LoadState=loaded\nType=oneshot\n'
    if test -f "$HOME/started"; then
      printf 'ActiveState=failed\nResult=exit-code\nExecMainExitTimestamp=@1800000002\n'
    else
      printf 'ActiveState=inactive\nResult=success\nExecMainExitTimestamp=@1800000001\n'
    fi ;;
  '--user --no-block start -- full.service') echo start >> "$HOME/started" ;;
  *) exit 1 ;;
esac
""")
    systemctl.chmod(0o700)
    binary = Path("/proc", str(rust_server.rust_pid()), "exe").resolve()
    report = backup_control / "status.json"
    marker = backup_control / "requests/start"
    def observe_once(done):
        with subprocess.Popen([binary, "backup-device", backup_control, "Testgerät", "full", "daily"],
                              env={**os.environ, "PATH": str(tmp_path), "HOME": str(tmp_path)}) as device:
            try:
                until = time.monotonic() + 5
                while not done():
                    assert device.poll() is None
                    assert time.monotonic() < until
                    time.sleep(.02)
            finally:
                device.terminate()

    observe_once(report.exists)
    status = rust_server.get(route, headers=admin).json()
    assert status["online"] and status["report"]["device"] == "Testgerät"
    assert status["report"]["database"]["last_success"] == 1800000000
    assert status["report"]["full"]["next"] == 1900000000
    start = {"generation": status["report"]["generation"]}
    assert rust_server.post(route, json=start, headers=guest).status_code == 403
    assert rust_server.post(route, json=start, headers={**admin, "X-Lumen-CSRF": ""}).status_code == 403
    assert rust_server.post(route, json=start, headers={**admin, "Origin": "https://foreign.invalid"}).status_code == 403
    assert not marker.exists()
    for _ in range(2):
        response = rust_server.post(route, json=start, headers=admin)
        assert response.status_code == 200 and response.json()["requested"]
    observe_once(lambda: not marker.exists() and not (backup_control / "starting").exists())
    after = rust_server.get(route, headers=admin).json()
    assert after["report"]["full"]["failed"]
    assert after["report"]["full"]["last_success"] == 1800000001
    assert (tmp_path / "started").read_text().splitlines() == ["start"]
    assert rust_server.post(route, json=start, headers=admin).status_code == 409
    data = after["report"]
    data["observed"] -= 200
    report.write_text(json.dumps(data))
    assert not rust_server.get(route, headers=admin).json()["online"]
    assert rust_server.post(route, json={"generation": data["generation"]}, headers=admin).status_code == 503
    assert not marker.exists()
    data.update(observed=int(time.time()))
    data["full"]["running"] = True
    report.write_text(json.dumps(data))
    assert rust_server.post(route, json={"generation": data["generation"]}, headers=admin).status_code == 409
    assert not marker.exists()
    rust_server.rust_env.pop("LUMEN_SERVER_BACKUP_CONTROL")
    rust_server.rust_restart()
    assert rust_server.get(route, headers=admin).json() == {"configured": False}
    assert rust_server.post(route, json=start, headers=admin).status_code == 503
