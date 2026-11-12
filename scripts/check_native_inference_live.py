"""Installed native UI -> verified HTTPS -> real queue; disposable account only.

The backup report checks real result delivery without requiring any provider key.
A text submission checks delayed cancellation. Model quality is qualified separately
by test_engine_live.py; this check never reads personal provider configuration.
"""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path.home() / ".local/share/lumen/files"))


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QSettings
    from desktop_backend import DesktopBackend, PREFIX, _workers
    import lumen_connect

    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
u=create_user('native-inference-'+uuid.uuid4().hex+'@test.invalid','Native inference test',secrets.token_urlsafe(32))
with connection() as db: token,csrf=new_session(db,u['id'])
print(json.dumps(dict(user=str(u['id']),workspace=str(u['workspace_id']),token=token,csrf=csrf)))
""")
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
        with urllib.request.urlopen(request, context=ca, timeout=15) as response:
            return json.load(response)

    app = QApplication.instance() or QApplication([])

    def wait(check):
        until = time.monotonic() + 40
        while time.monotonic() < until:
            app.processEvents()
            if check():
                return
            time.sleep(0.025)
        raise AssertionError("Native bridge did not reach expected state")

    backend = None
    try:
        device = api("/devices", dict(name="Native HTTPS test", capabilities=["tasks"]))
        with tempfile.TemporaryDirectory(prefix="lumen-native-inference-") as tmp:
            lumen_connect.CONFIG = Path(tmp) / "connection.json"
            lumen_connect.save_private(
                lumen_connect.CONFIG,
                json.dumps(
                    dict(server=base, token=device["token"], ca_file=str(ROOT / ".runtime/server-ca.crt"))
                ),
            )
            backend = DesktopBackend(tmp)
            backend.settings = QSettings(tmp + "/native.ini", QSettings.IniFormat)
            errors = []
            results = []
            backend.failed.connect(errors.append)
            backend.completed.connect(lambda *args: results.append(args))
            assert backend.set_execution("server")
            report = api(
                "/tasks",
                dict(
                    workspace_id=fixture["workspace"],
                    kind="backup_check",
                    prompt="Synthetic native transport check",
                    idempotency_key=str(uuid4()),
                ),
            )
            backend.select_session(PREFIX + backend.binding + "/" + report["id"])
            wait(lambda: bool(results))
            assert results[-1][0], errors
            assert "Native HTTPS test" in results[-1][1]
            assert backend.messages[-1]["parts"][0]["text"] == results[-1][1]
            backend.new_conversation()
            backend.send("Reply with the number seven. Synthetic cancellation test.")
            backend.stop()
            wait(lambda: len(results) == 2)
            assert results[-1] == (False, "Abgebrochen"), results[-1]
            state = api("/tasks/" + backend.identity())
            assert state["state"] == "cancelled"
            assert backend.pending() == []
            backend.shutdown()
            wait(lambda: not _workers)
            print(
                "PASS: installed native backend, verified HTTPS, real queue result, transcript, text submission and cancellation after acknowledgement."
            )
    finally:
        if backend:
            backend.shutdown()
        container(
            """from server.db import connection
from uuid import UUID
from server.files import storage
u=UUID(%r)
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'native-inference-%%%%@test.invalid'",(u,)).fetchone()
 files=db.execute('SELECT id FROM files WHERE author_id=%%s',(u,)).fetchall()
 db.execute("UPDATE tasks SET state='cancelled' WHERE actor_id=%%s AND state NOT IN ('completed','failed','cancelled')",(u,))
 db.execute('DELETE FROM outbox WHERE task_id IN(SELECT id FROM tasks WHERE actor_id=%%s)',(u,))
 db.execute('DELETE FROM tasks WHERE actor_id=%%s',(u,))
 db.execute('DELETE FROM files WHERE author_id=%%s',(u,))
 db.execute('DELETE FROM events WHERE workspace_id IN(SELECT id FROM workspaces WHERE owner_id=%%s)',(u,))
 for table in ('devices','sessions','memberships'): db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
for row in files:(storage()/str(row['id'])).unlink(missing_ok=True)
"""
            % fixture["user"]
        )


if __name__ == "__main__":
    main()
