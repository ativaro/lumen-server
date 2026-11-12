"""Installed notification clients over verified HTTPS; only synthetic accounts/data."""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".runtime/notification-release/browser-fixture.json"
BASE = "https://localhost:18443"


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def cleanup():
    fixture = json.loads(STATE.read_text())
    container(
        """from uuid import UUID
from server.db import connection
u=UUID(%r)
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'notification-check-%%%%@test.invalid'",(u,)).fetchone()
 for table in ('notifications','devices','sessions','memberships'):db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
"""
        % fixture["user"]
    )
    STATE.unlink()
    STATE.with_name("browser-state.json").unlink(missing_ok=True)
    print("Synthetic notification account and sessions removed.")


def main():
    if STATE.exists():
        raise RuntimeError("Clean up the previous fixture with --cleanup first.")
    os.umask(0o077)
    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
u=create_user('notification-check-'+uuid.uuid4().hex+'@test.invalid','Notification verification',secrets.token_urlsafe(32))
with connection() as db: token,csrf=new_session(db,u['id'])
print(json.dumps(dict(user=str(u['id']),token=token,csrf=csrf)))
""")
    )
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(fixture))
    context = ssl.create_default_context(cafile=str(ROOT / ".runtime/server-ca.crt"))

    def api(path, body=None):
        req = urllib.request.Request(
            BASE + "/api" + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Origin": BASE,
                "X-Lumen-CSRF": fixture["csrf"],
                "Cookie": "lumen_session=" + fixture["token"],
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, context=context, timeout=15) as response:
            return json.load(response)

    row = api(
        "/notifications/reminders",
        {
            "title": "Ergebnis zur Prüfung",
            "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "idempotency_key": str(uuid4()),
        },
    )
    devices = [
        api("/devices", {"name": name}) for name in ("Notification desktop one", "Notification desktop two")
    ]
    with tempfile.TemporaryDirectory(prefix="lumen-notification-live-") as directory:
        roots = [Path(directory) / str(i) for i in range(2)]
        for root, device in zip(roots, devices):
            config = root / "config/lumen-server"
            config.mkdir(parents=True)
            (config / "connection.json").write_text(
                json.dumps(
                    {
                        "server": BASE,
                        "token": device["token"],
                        "device_id": device["id"],
                        "ca_file": str(ROOT / ".runtime/server-ca.crt"),
                    }
                )
            )

        def native(index, code):
            root = roots[index]
            env = dict(
                os.environ,
                XDG_CONFIG_HOME=str(root / "config"),
                XDG_STATE_HOME=str(root / "state"),
                PYTHONPATH=str(Path.home() / ".local/share/lumen/files"),
                DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent/lumen-test-bus",
            )
            prefix = "import lumen_connect as c, notification_sync as s, lumen_notifications as n\ncfg=c.read_config()\n"
            result = subprocess.run(
                ["/usr/bin/python", "-c", prefix + code], env=env, capture_output=True, text=True, timeout=20
            )
            if result.returncode:
                raise RuntimeError(result.stderr)

        poll = "s.synchronize(cfg,c.request(cfg,'/bridge/sync'),c.request)\n"
        for index in range(2):
            native(index, poll + "assert len(n.snapshot()['items'])==1")
        native(
            0, "identity=n.snapshot()['items'][0]['id'];n.change(identity,'now');n.change(identity,'read')"
        )
        native(0, poll)
        assert api("/notifications")["items"][0]["read"]
        native(1, poll + "assert n.snapshot()['items'][0]['read']")
        current = api("/notifications")["items"][0]
        api("/notifications/" + str(row["id"]), {"revision": current["state_revision"], "archived": True})
        native(0, poll + "assert n.snapshot()['items'][0]['archived']")
        native(1, poll + "assert n.snapshot()['items'][0]['archived']")
        current = api("/notifications")["items"][0]
        api(
            "/notifications/" + str(row["id"]),
            {"revision": current["state_revision"], "archived": False, "read": False},
        )
    STATE.with_name("browser-state.json").write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "lumen_session",
                        "value": fixture["token"],
                        "domain": "localhost",
                        "path": "/",
                        "expires": -1,
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    }
                ],
                "origins": [],
            }
        )
    )
    print(
        "PASS: installed clients, verified HTTPS, two profiles, queued offline click, process restart, shared web read/archive state. Browser fixture ready."
    )


if __name__ == "__main__":
    if "--cleanup" in sys.argv:
        cleanup()
    else:
        main()
