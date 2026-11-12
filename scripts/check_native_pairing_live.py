"""Verify native consent, TLS and real background sync against local Compose using one disposable account."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode
import urllib.request
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "desktop"))


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    import lumen_connect_gui as gui

    original_run = subprocess.run
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=" + env["XDG_RUNTIME_DIR"] + "/bus")
    unit = "lumen-pairing-check-" + uuid4().hex
    code = """import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
with connection() as db:
 user=create_user('native-'+uuid.uuid4().hex+'@test.invalid','Native Pairing Test',secrets.token_urlsafe(32),db=db)
 token,csrf=new_session(db,user['id'])
 print(json.dumps({'id':str(user['id']),'token':token,'csrf':csrf}))
"""
    fixture = json.loads(
        subprocess.check_output(
            ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=root
        )
    )
    base = "https://localhost:18443"

    def api(path, body=None, method=None):
        request = urllib.request.Request(
            base + "/api" + path,
            headers={
                "Origin": base,
                "X-Lumen-CSRF": fixture["csrf"],
                "Cookie": "lumen_session=" + fixture["token"],
                "Content-Type": "application/json",
            },
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
        )
        with urllib.request.urlopen(request, context=gui.client.tls_context({}), timeout=10) as response:
            return json.load(response)

    app = QApplication.instance() or QApplication([])

    def wait(predicate, seconds=15):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            app.processEvents()
            if predicate():
                return
            QTest.qWait(25)
        raise AssertionError("Live native connection did not reach the expected state")

    try:
        metrics = api("/system")
        assert 0 <= metrics["cpu_busy"] <= metrics["cpu_total"]
        assert 0 < metrics["memory_used"] <= metrics["memory_total"]
        with tempfile.TemporaryDirectory(prefix="lumen-native-check-") as directory:
            gui.client.ROOT = Path(directory)
            gui.client.CONFIG = Path(directory) / "connection.json"

            def run(command, *args, **kwargs):
                if command[:4] == ["systemctl", "--user", "enable", "--now"]:
                    return original_run(
                        [
                            "systemd-run",
                            "--user",
                            "--collect",
                            "--unit=" + unit,
                            str(Path.home() / ".local/share/lumen/bin/lumen-python"),
                            str(root / "desktop/lumen_connect.py"),
                            "--config-dir",
                            directory,
                            "watch",
                        ],
                        env=env,
                        capture_output=True,
                        timeout=15,
                    )
                return original_run(command, *args, **kwargs)

            gui.subprocess.run = run
            pairing = api("/device-pairings", {"name": "Native synthetic desktop"})
            uri = "lumen-server://pair?" + urlencode(
                {"server": base, "id": pairing["id"], "code": pairing["code"]}
            )
            dialog = gui.PairingDialog(uri)
            dialog.show()
            wait(lambda: dialog.approve.isEnabled())
            assert api("/devices") == [] and not gui.client.CONFIG.exists()
            QTest.mouseClick(dialog.approve, Qt.LeftButton)
            wait(lambda: "ist verbunden" in dialog.title.text())
            assert "läuft jetzt" in dialog.status.text()
            assert gui.client.CONFIG.stat().st_mode & 0o777 == 0o600
            wait(lambda: (Path(directory) / "memory.sqlite3").exists())
            assert api("/device-pairings/" + pairing["id"])["state"] == "connected"
            device = api("/devices")[0]
            api("/devices/" + device["id"], method="DELETE")
            wait(lambda: not gui.client.CONFIG.exists(), seconds=45)
            assert list(Path(directory).glob("disconnected-*.json"))
            dialog.accept()
            print(
                "PASS: real HTTPS request → native consent → private credentials → background sync → revocation."
            )
    finally:
        gui.subprocess.run = original_run
        original_run(["systemctl", "--user", "stop", unit], env=env, capture_output=True)
        cleanup = """from server.db import connection
from uuid import UUID
with connection() as db:
 uid=UUID(%r)
 row=db.execute('SELECT email FROM users WHERE id=%%s',(uid,)).fetchone()
 assert row and row['email'].startswith('native-') and row['email'].endswith('@test.invalid')
 for table in ('device_pairings','devices','sessions','memberships'):
  db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(uid,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(uid,))
 db.execute('DELETE FROM users WHERE id=%%s',(uid,))
""" % fixture["id"]
        original_run(
            ["docker", "compose", "exec", "-T", "api", "python", "-"],
            input=cleanup,
            text=True,
            cwd=root,
            check=True,
            capture_output=True,
        )


if __name__ == "__main__":
    main()
