"""Real HTTPS + native system-snapshot consent with an isolated disposable account."""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    import lumen_connect_gui as gui

    code = """import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
with connection() as db:
 user=create_user('snapshot-'+uuid.uuid4().hex+'@test.invalid','Snapshot test',secrets.token_urlsafe(32),db=db)
 token,csrf=new_session(db,user['id'])
 print(json.dumps({'id':str(user['id']),'token':token,'csrf':csrf}))
"""
    fixture = json.loads(
        subprocess.check_output(
            ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
        )
    )
    base = "https://localhost:18443"
    ca = ssl.create_default_context(cafile=str(ROOT / ".runtime/server-ca.crt"))

    def api(path, body=None):
        request = urllib.request.Request(
            base + "/api" + path,
            headers={
                "Origin": base,
                "X-Lumen-CSRF": fixture["csrf"],
                "Cookie": "lumen_session=" + fixture["token"],
                "Content-Type": "application/json",
            },
            data=json.dumps(body).encode() if body is not None else None,
        )
        with urllib.request.urlopen(request, context=ca, timeout=10) as response:
            return json.load(response)

    app = QApplication.instance() or QApplication([])

    def wait(check):
        until = time.monotonic() + 15
        while time.monotonic() < until:
            app.processEvents()
            if check():
                return
            time.sleep(0.025)
        raise AssertionError("Snapshot consent did not reach expected state")

    try:
        device = api("/devices", {"name": "Native snapshot fixture", "capabilities": ["desktop", "system_read"]})
        with tempfile.TemporaryDirectory(prefix="lumen-snapshot-test-") as directory:
            gui.client.ROOT = Path(directory)
            gui.client.CONFIG = Path(directory) / "connection.json"
            gui.client.save_private(
                gui.client.CONFIG,
                json.dumps(
                    {
                        "server": base,
                        "token": device["token"],
                        "ca_file": str(ROOT / ".runtime/server-ca.crt"),
                    }
                ),
            )
            for approve in (False, True):
                offline = api("/devices", {"name": "Offline diagnostic fixture", "capabilities": ["desktop", "system_read"]})
                request = {"request_id": str(uuid4()), "devices": [device["id"], offline["id"]]}
                batch = api("/device-diagnostics", request)
                action = next(row for row in batch["actions"] if row["device_id"] == device["id"])
                replay = api("/device-diagnostics", request)
                assert [row["id"] for row in replay["actions"]] == [row["id"] for row in batch["actions"]]
                dialog = gui.SnapshotDialog(action["id"])
                dialog.show()
                try:
                    wait(lambda: dialog.open.isEnabled())
                except AssertionError:
                    raise AssertionError(
                        (
                            dialog.status.text(),
                            dialog.worker.isRunning(),
                            dialog.worker.isFinished(),
                            bool(dialog.worker.result),
                            dialog.worker.error,
                        )
                    ) from None

                def status():
                    return api("/desktop-actions/" + action["id"])

                assert status()["result"] is None and status()["state"] == "pending"
                assert dialog.snapshot and "processes" not in dialog.snapshot
                QTest.mouseClick(dialog.open if approve else dialog.decline, Qt.LeftButton)
                wait(lambda: not dialog.isVisible())
                result = status()
                summary = api("/device-diagnostics/" + batch["id"])
                assert len(summary["actions"]) == 2
                assert (
                    next(row for row in summary["actions"] if row["device_id"] == offline["id"])["state"]
                    == "pending"
                )
                assert result["state"] == ("completed" if approve else "declined")
                if approve:
                    assert result["result"]["cores"] >= 1
                    assert result["result"]["memory_total"] > 0
                else:
                    assert result["result"] is None
        print(
            "PASS: real HTTPS multi-device diagnostic receipt/offline target; native preview -> decline without data, explicit consent -> bounded CPU/RAM/disk/network snapshot."
        )
    finally:
        cleanup = """from server.db import connection
from uuid import UUID
with connection() as db:
 uid=UUID(%r)
 row=db.execute('SELECT email FROM users WHERE id=%%s',(uid,)).fetchone()
 assert row and row['email'].startswith('snapshot-') and row['email'].endswith('@test.invalid')
 for table in ('desktop_actions','devices','sessions','memberships'):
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
