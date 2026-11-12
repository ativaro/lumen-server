"""Real HTTPS, isolated account, one native pairing approval and repeated headless reads."""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from urllib.parse import urlencode
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))


def main():
    import urllib.request
    import lumen_connect as client
    import lumen_connect_gui as gui
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QPoint

    create = """import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
with connection() as db:
 user=create_user('device-status-'+uuid.uuid4().hex+'@test.invalid','Device status test',secrets.token_urlsafe(32),db=db)
 token,csrf=new_session(db,user['id'])
 print(json.dumps({'id':str(user['id']),'token':token,'csrf':csrf}))
"""
    fixture = json.loads(
        subprocess.check_output(
            ["docker", "compose", "exec", "-T", "api", "python", "-"], input=create.encode(), cwd=ROOT
        )
    )
    base = "https://localhost:18443"
    context = ssl.create_default_context(cafile=str(ROOT / ".runtime/server-ca.crt"))

    def api(path, body=None, method=None):
        req = urllib.request.Request(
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
        with urllib.request.urlopen(req, context=context, timeout=15) as response:
            return json.load(response)

    app = QApplication.instance() or QApplication([])

    def wait(predicate):
        until = time.monotonic() + 15
        while time.monotonic() < until:
            app.processEvents()
            if predicate():
                return
            QTest.qWait(20)
        raise AssertionError("Native pairing did not complete")

    try:
        pairing = api(
            "/device-pairings", {"name": "Disposable Desktop", "capabilities": ["desktop", "system_read"]}
        )
        uri = "lumen-server://pair?" + urlencode(dict(server=base, id=pairing["id"], code=pairing["code"]))
        with (
            tempfile.TemporaryDirectory(prefix="lumen-device-status-") as directory,
            patch.object(client, "ROOT", Path(directory)),
            patch.object(client, "CONFIG", Path(directory) / "connection.json"),
            patch.object(client, "tls_context", return_value=context),
        ):
            dialog = gui.PairingDialog(uri)
            dialog.show()
            wait(lambda: dialog.approve.isEnabled())
            assert "ohne weitere Rückfragen" in dialog.permissions.text()
            assert not client.CONFIG.exists()
            # Do not enable the real user's service for a disposable test profile.
            with patch.object(gui.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
                QTest.mouseClick(dialog.approve, Qt.LeftButton)
                wait(lambda: "ist verbunden" in dialog.title.text())
            dialog.accept()
            config = client.read_config()
            assert client.system_access_allowed(config)
            client.report_inventory(config)
            for _ in range(2):
                batch = api(
                    "/device-diagnostics", {"request_id": str(uuid4()), "devices": [config["device_id"]]}
                )
                identity = batch["actions"][0]["id"]
                with patch.object(
                    client.subprocess,
                    "Popen",
                    side_effect=AssertionError("System query opened a GUI/process"),
                ):
                    client.desktop_requests(config)
                result = api("/desktop-actions/" + identity)
                assert result["state"] == "completed" and result["result"]["memory_total"] > 0
                assert "processes" not in result["result"]
                client.desktop_requests(config)
                assert api("/desktop-actions/" + identity)["revision"] == result["revision"]
            devices = api("/devices")
            assert devices[0]["inventory"]["status_access"] is True
            assert devices[0]["snapshot"]["cores"] >= 1
            service = api(
                "/device-management",
                {"request_id": str(uuid4()), "devices": [config["device_id"]], "operation": "services"},
            )
            progress_counts = []
            original_request = client.request
            def observe_request(cfg, route, body=None):
                result = original_request(cfg, route, body)
                if route.endswith("/progress"):
                    current = api("/desktop-actions/" + service["actions"][0]["id"])
                    progress_counts.append(len(current["progress"]["checks"]))
                return result
            with patch.object(client, "request", side_effect=observe_request):
                client.management_request(config, service["actions"][0]["id"])
            assert progress_counts == [0, 1, 2, 3]
            assert api("/device-management/" + service["id"])["actions"][0]["state"] == "completed"
            # A pre-1.3 connection adopts the default automatically, with no extra consent.
            config.pop("system_access", None)
            config["capabilities"] = ["desktop"]
            client.save_private(client.CONFIG, json.dumps(config))
            api("/devices/" + config["device_id"] + "/permissions", {"capabilities": ["desktop"]}, "PUT")
            client.report_inventory(config)
            assert client.system_access_allowed(config)
            connection = gui.ConnectionDialog()
            connection.show()
            wait(lambda: connection.refresh_button.isEnabled())
            assert connection.system_access_button.isChecked()
            QTest.mouseClick(connection.system_access_button, Qt.LeftButton, pos=QPoint(10, connection.system_access_button.height() // 2))
            wait(lambda: connection.refresh_button.isEnabled())
            assert not client.system_access_allowed(config)
            assert not connection.system_access_button.isChecked()
            connection.accept()
            reopened = gui.ConnectionDialog()
            reopened.show()
            wait(lambda: reopened.refresh_button.isEnabled())
            assert not reopened.system_access_button.isChecked()
            reopened.accept()
            try:
                api("/device-diagnostics", {"request_id": str(uuid4()), "devices": [config["device_id"]]})
            except urllib.error.HTTPError as error:
                assert error.code == 403
            else:
                raise AssertionError("Revoked system access still accepted")
        print(
            "PASS: real HTTPS/native pairing -> two dialog-free bounded system queries, no replay, read-only service check, latest metrics, legacy opt-out defaults, native switch persistence and local/server revocation."
        )
    finally:
        cleanup = """from server.db import connection
from uuid import UUID
with connection() as db:
 uid=UUID(%r)
 row=db.execute('SELECT email FROM users WHERE id=%%s',(uid,)).fetchone()
 assert row and row['email'].startswith('device-status-') and row['email'].endswith('@test.invalid')
 for table in ('desktop_actions','device_pairings','devices','sessions','memberships'):
  db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(uid,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(uid,))
 db.execute('DELETE FROM users WHERE id=%%s',(uid,))
""" % fixture["id"]
        subprocess.run(
            ["docker", "compose", "exec", "-T", "api", "python", "-"],
            input=cleanup,
            text=True,
            cwd=ROOT,
            check=True,
            capture_output=True,
        )


if __name__ == "__main__":
    main()
