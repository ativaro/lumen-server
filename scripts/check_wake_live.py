"""Verified HTTPS + installed connector. Synthetic accounts; packet emission stubbed."""

import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path.home() / ".local/share/lumen/files"))


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def main():
    import lumen_connect as client

    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
with connection() as db:
 u=create_user('wake-'+uuid.uuid4().hex+'@test.invalid','Synthetic wake test',secrets.token_urlsafe(32),db=db)
 token,csrf=new_session(db,u['id'])
 print(json.dumps(dict(id=str(u['id']),token=token,csrf=csrf)))
""")
    )
    base = "https://localhost:18443"
    ca = ssl.create_default_context(cafile=str(ROOT / ".runtime/server-ca.crt"))

    def api(path, body=None, method=None):
        request = urllib.request.Request(
            base + "/api" + path,
            method=method,
            headers={
                "Origin": base,
                "Cookie": "lumen_session=" + fixture["token"],
                "X-Lumen-CSRF": fixture["csrf"],
                "Content-Type": "application/json",
            },
            data=json.dumps(body).encode() if body is not None else None,
        )
        with urllib.request.urlopen(request, context=ca, timeout=10) as response:
            return json.load(response)

    try:
        target = api("/devices", dict(name="Synthetic sleeper", capabilities=[]))
        relay = api("/devices", dict(name="Synthetic relay", capabilities=["desktop", "wake"]))
        cfg = dict(server=base, token=relay["token"], ca_file=str(ROOT / ".runtime/server-ca.crt"))
        client.request(cfg, "/bridge/me")
        profile = dict(relay=relay["id"], mac="02:11:22:33:44:55", broadcast="192.168.150.255")
        path = "/devices/" + target["id"] + "/wake"
        api(path, profile, "PUT")
        body = dict(request_id=str(uuid4()))
        action = api(path, body)
        assert api(path, body)["id"] == action["id"]
        packets = []
        # Never send a real packet from the development host.
        client.send_wake_packet = lambda value: packets.append(value)
        with tempfile.TemporaryDirectory(prefix="lumen-wake-test-") as directory:
            client.ROOT = Path(directory)
            client.desktop_requests(cfg)
            client.desktop_requests(cfg)
            assert packets == [profile]
            result = api("/desktop-actions/" + action["id"])
            assert result["state"] == "completed" and result["result"] is None
            api(path, {}, "DELETE")
            try:
                client.request(cfg, "/bridge/actions/" + action["id"])
            except urllib.error.HTTPError as error:
                assert error.code == 403
            else:
                raise AssertionError("Removed profile still usable")
        print(
            "PASS: real HTTPS, installed connector, owned target/relay, receipt replay, exactly one stubbed packet, completion and withdrawn profile. No real wake packet emitted."
        )
    finally:
        container(
            """from server.db import connection
from uuid import UUID
with connection() as db:
 u=UUID(%r)
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'wake-%%%%@test.invalid'",(u,)).fetchone()
 for table in ('desktop_actions','devices','sessions','memberships'):db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
"""
            % fixture["id"]
        )


if __name__ == "__main__":
    main()
