"""Installed native project/Drive clients against verified local HTTPS; synthetic data only."""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path.home() / ".local/share/lumen/files"


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def main():
    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
u=create_user('desktop-sync-'+uuid.uuid4().hex+'@test.invalid','Desktop sync verification',secrets.token_urlsafe(32))
with connection() as db: token,csrf=new_session(db,u['id'])
print(json.dumps(dict(user=str(u['id']),workspace=str(u['workspace_id']),token=token,csrf=csrf)))
""")
    )
    base = "https://localhost:18443"
    ca = ROOT / ".runtime/server-ca.crt"

    def api(path, body=None, method=None):
        req = urllib.request.Request(
            base + "/api" + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Origin": base,
                "X-Lumen-CSRF": fixture["csrf"],
                "Cookie": "lumen_session=" + fixture["token"],
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(
            req, context=ssl.create_default_context(cafile=str(ca)), timeout=20
        ) as response:
            return json.load(response)

    try:
        devices = [
            api("/devices", dict(name="Synthetic desktop " + str(i), capabilities=["drive", "projects"]))
            for i in range(2)
        ]
        with tempfile.TemporaryDirectory(prefix="lumen-desktop-sync-") as temporary:
            roots = [Path(temporary) / str(i) for i in range(2)]
            envs = []
            for root, device in zip(roots, devices):
                root.mkdir()
                (root / "local-drive").mkdir()
                config = root / "config/lumen-server/connection.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps(dict(server=base, token=device["token"], ca_file=str(ca))))
                config.chmod(0o600)
                envs.append(
                    dict(
                        os.environ,
                        PYTHONPATH=str(NATIVE),
                        XDG_CONFIG_HOME=str(root / "config"),
                        XDG_DATA_HOME=str(root / "data"),
                        LUMEN_DATA=str(root / "state"),
                        LUMEN_TOOLS_DATA=str(root / "tools"),
                        LUMEN_LANGUAGE="de",
                    )
                )

            def native(i, code):
                result = subprocess.run(
                    [sys.executable, "-c", code], env=envs[i], text=True, capture_output=True, timeout=90
                )
                if result.returncode:
                    raise RuntimeError("Native synthetic client failed: " + result.stderr[-2000:])
                return result.stdout.strip()

            project = native(
                0,
                "from tools_data import Library; from projects_data import Projects; import projects_sync as s; l=Library('workbench'); Projects(l); p=l.create('HTTPS Desktop project',notes='Created on desktop'); s.configure(l,True,p); s.synchronize(l); print(p)",
            )
            import uuid

            workspace = str(uuid.UUID(project))
            remote = api("/projects/" + workspace)["project"]
            assert remote["notes"] == "Created on desktop"
            api(
                "/projects/" + workspace + "/items/" + workspace,
                dict(
                    title="HTTPS Server project", notes="Edited in browser API", revision=remote["revision"]
                ),
                "PUT",
            )
            native(
                1,
                "from tools_data import Library; from projects_data import Projects; import projects_sync as s; l=Library('workbench'); Projects(l); s.configure(l,True); s.synchronize(l); assert l.get("
                + repr(project)
                + ")[ 'notes']=='Edited in browser API'",
            )
            for root in roots:
                (root / "local-drive/Photos").mkdir()
            (roots[0] / "local-drive/Photos/hello.txt").write_text("Native HTTPS upload")
            for i in range(2):
                native(
                    i,
                    "import drive_sync as s; r=s.configure("
                    + repr(str(roots[i] / "local-drive"))
                    + ","
                    + repr(fixture["workspace"])
                    + "); s.synchronize(r['id']); assert not s.read()['roots'][0]['conflicts']",
                )
            assert (roots[1] / "local-drive/Photos/hello.txt").read_text() == "Native HTTPS upload"
            row = api("/drive/inventory?workspace=" + fixture["workspace"])["items"][0]
            api(
                "/files/" + row["id"],
                dict(name="server-name.txt", folder_id=row["folder_id"], revision=row["revision"]),
                "PATCH",
            )
            native(0, "import drive_sync as s;s.synchronize()")
            assert (roots[0] / "local-drive/Photos/server-name.txt").read_text() == "Native HTTPS upload"
            (roots[0] / "local-drive/Photos/server-name.txt").write_text("Offline desktop edit")
            # A fresh process exercises the same entrypoint used by the connector.
            native(0, "import runpy;runpy.run_module('drive_sync',run_name='__main__')")
            native(1, "import drive_sync as s;s.synchronize()")
            assert (roots[1] / "local-drive/Photos/server-name.txt").read_text() == "Offline desktop edit"
            native(
                0,
                """import os
os.environ['QT_QPA_PLATFORM']='offscreen'
from pathlib import Path
from PySide6.QtCore import QSettings
from app import Window,create_app
import drive_sync,drive_browser,lumen_connect
app=create_app()
root=Path(os.environ['XDG_DATA_HOME']); root.mkdir(exist_ok=True)
source=root/'Browser folder'; source.mkdir(); (source/'nested').mkdir(); (source/'nested'/'sample.txt').write_text('Browser transfer')
target=root/'Downloads';target.mkdir()
window=Window(str(root),QSettings(str(root/'files.ini'),QSettings.IniFormat))
class Job:
 def check(self):pass
class Progress:
 def emit(self,_):pass
job=Job();job.progress=Progress()
config=lumen_connect.read_config()
space=drive_sync.request(config,'/spaces')[0]['id']
window.drive.upload_entries(config,[str(source)],space,None,{},job)
inventory=drive_sync.inventory(config,space)
folder=next(r for r in inventory['folders'].values() if r['name']=='Browser folder')
window.drive.download_into(config,[drive_browser.location(space,folder['id'])],str(target),job)
assert (target/'Browser folder/nested/sample.txt').read_text()=='Browser transfer'
window.close();app.processEvents()
""",
            )
            print(
                "PASS: installed native clients, verified HTTPS, project create/web edit, two Drive devices, upload/download, web rename, offline edit, process restart and native browser folder upload/download."
            )
    finally:
        container(
            """from uuid import UUID
from server.db import connection
from server.storage import Objects,target
u=UUID(%r)
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'desktop-sync-%%%%@test.invalid'",(u,)).fetchone()
 for row in db.execute('SELECT storage_target,coalesce(storage_key,id::text) key FROM files WHERE author_id=%%s',(u,)).fetchall():Objects(target(row['storage_target'])).delete(row['key'])
 db.execute('DELETE FROM files WHERE author_id=%%s',(u,))
 db.execute('DELETE FROM project_items WHERE workspace_id IN (SELECT id FROM workspaces WHERE owner_id=%%s)',(u,))
 db.execute('DELETE FROM file_folders WHERE workspace_id IN (SELECT id FROM workspaces WHERE owner_id=%%s)',(u,))
 db.execute('DELETE FROM events WHERE workspace_id IN (SELECT id FROM workspaces WHERE owner_id=%%s)',(u,))
 for table in ('devices','sessions','memberships'):db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
"""
            % fixture["user"]
        )


if __name__ == "__main__":
    main()
