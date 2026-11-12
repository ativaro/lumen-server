"""Verified HTTPS + installed connector. Synthetic accounts; packet emission stubbed."""

import json
from pathlib import Path
import ssl
import subprocess
import sys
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
        device = api("/devices", dict(name="Synthetic managed desktop", capabilities=["desktop", "manage"]))
        cfg = dict(server=base, token=device["token"], ca_file=str(ROOT / ".runtime/server-ca.crt"))
        client.report_inventory(cfg)
        rows=api("/devices")
        assert rows[0]["inventory"]["connector"] == "1.2"
        key=str(uuid4())
        batch=api("/device-management",dict(request_id=key,devices=[device["id"]],operation="services"))
        client.management_request(cfg,batch['actions'][0]['id'])
        status=api('/device-management/'+key)['actions'][0]
        assert status['state']=='completed' and 'lumen-watch.service' in status['result']['services']
        group='/device-groups/'+str(uuid4())
        api(group,dict(name='Synthetic group',devices=[device['id']]),'PUT')
        assert len(api('/device-groups'))==1
        api(group,None,'DELETE')
        print('PASS: HTTPS, installed inventory, fixed read-only service check, result receipt and group persistence. No service restarted or software installed.')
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
