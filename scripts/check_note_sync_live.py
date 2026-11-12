"""Two isolated native notebooks -> verified HTTPS; no personal notes/config used."""

import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path.home() / ".local/share/lumen/files"


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def main():
    import urllib.request

    sys.path.insert(0, str(NATIVE))
    from lumen_store import Store
    from wissen_data import Notebook

    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
u=create_user('note-sync-'+uuid.uuid4().hex+'@test.invalid','Note sync test',secrets.token_urlsafe(32))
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
            req, context=ssl.create_default_context(cafile=str(ca)), timeout=15
        ) as res:
            return json.load(res)

    try:
        devices = [
            api("/devices", dict(name="Synthetic notebook " + str(i), capabilities=["notes"]))
            for i in range(2)
        ]
        with tempfile.TemporaryDirectory(prefix="lumen-note-sync-") as tmp:
            books = []
            envs = []
            for i, device in enumerate(devices):
                root = Path(tmp) / str(i)
                book = Notebook(Store(root / "state"), root / "notes", create=True)
                books.append(book)
                config = root / "config/lumen-server/connection.json"
                config.parent.mkdir(parents=True)
                config.write_text(json.dumps(dict(server=base, token=device["token"], ca_file=str(ca))))
                config.chmod(0o600)
                envs.append(
                    dict(
                        os.environ,
                        XDG_CONFIG_HOME=str(root / "config"),
                        LUMEN_DATA=str(root / "state"),
                        LUMEN_LANGUAGE="de",
                    )
                )

            def native(i, action, **values):
                request = dict(
                    store=str(books[i].store.directory), root=str(books[i].root), action=action, **values
                )
                process = subprocess.run(
                    [sys.executable, str(NATIVE / "wissen_data.py")],
                    input=json.dumps(request),
                    text=True,
                    capture_output=True,
                    env=envs[i],
                    timeout=60,
                )
                if process.returncode:
                    raise RuntimeError(process.stderr)
                return json.loads(process.stdout)

            for i in range(2):
                info = native(i, "sync_info")
                assert not info["enabled"] and info["allowed"]
                native(i, "sync_config", expected=info["scope"], enabled=True)
            a, b = books
            note = a.create("Synthetic note", "Initial text")
            native(0, "sync")
            native(1, "sync")
            first = a.read(note["path"])
            identity = first["note_id"]
            assert b.scan()["notes"][0]["note_id"] == identity
            a.write(first["path"], "# Synthetic note\n\nOffline desktop edit", first["hash"])
            api(
                "/documents/" + identity,
                dict(revision=1, title="Web title", body="Server edit"),
                method="PATCH",
            )
            result = native(0, "sync")
            assert len(result["conflicts"]) == 1
            assert "Offline desktop edit" in a.read(result["conflicts"][0])["text"]
            assert "Server edit" in a.read(first["path"])["text"]
            native(0, "sync")
            native(1, "sync")
            assert len(b.scan()["notes"]) == 2
            # Local deletion versus a new web edit restores the edited note.
            current = a.read(first["path"])
            a.remove(current["path"], current["hash"])
            api(
                "/documents/" + identity,
                dict(revision=2, title="Keep web edit", body="Kept after local delete"),
                method="PATCH",
            )
            result = native(0, "sync")
            assert result["conflicts"] and "Kept after local delete" in a.read(first["path"])["text"]
            # Ordinary deletion replicates; tombstone replay remains harmless.
            api("/documents/" + identity + "?revision=3", method="DELETE")
            native(0, "sync")
            native(1, "sync")
            native(0, "sync")
            assert not any(n["note_id"] == identity for n in b.scan()["notes"])
            # Folder paths and explicitly enabled attachments survive two native clients.
            for i in range(2):
                info = native(i, "sync_info")
                native(i, "sync_config", expected=info["scope"], enabled=True, attachments=True)
            a.create_collection("Travel")
            (a.root / "attachments").mkdir(exist_ok=True)
            raw = b"Synthetic attachment - no personal data"
            (a.root / "attachments/original.bin").write_bytes(raw)
            linked = a.create("Attachment", "[file](../attachments/original.bin)", folder="Travel")
            native(0, "sync")
            native(1, "sync")
            received = b.read(linked["path"])
            assert received["text"] == a.read(linked["path"])["text"]
            import hashlib

            assert (b.root / "attachments" / (hashlib.sha256(raw).hexdigest() + ".bin")).read_bytes() == raw
            (a.root / linked["path"]).rename(a.root / "Travel/Renamed.md")
            native(0, "sync")
            native(1, "sync")
            assert (b.root / "Travel/Renamed.md").exists() and not (b.root / linked["path"]).exists()
            current = a.read("Travel/Renamed.md")
            a.write(current["path"], current["text"] + "\nBackground update", current["hash"])
            native(0, "sync")
            subprocess.run(
                [sys.executable, str(NATIVE / "wissen_sync.py")],
                env=envs[1],
                check=True,
                capture_output=True,
                timeout=65,
            )
            assert "Background update" in b.read("Travel/Renamed.md")["text"]
            # A revoked token cannot sync or erase local content; the other still works.
            before = {p: p.read_bytes() for p in a.root.rglob("*.md")}
            container(
                "from server.db import connection\nfrom uuid import UUID\nwith connection() as db: db.execute('UPDATE devices SET revoked=true WHERE id=%s',(UUID("
                + repr(devices[0]["id"])
                + "),))"
            )
            try:
                native(0, "sync")
            except RuntimeError:
                pass
            else:
                raise AssertionError("Revoked device accepted")
            assert before == {p: p.read_bytes() for p in a.root.rglob("*.md")}
            native(1, "sync")
            print(
                "PASS: two installed native CLI clients, verified HTTPS, opt-in, web/offline conflicts, deletion races, tombstones, restart checkpoints and revocation."
            )
    finally:
        container(
            """from server.db import connection
from uuid import UUID
u=UUID(%r)
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'note-sync-%%%%@test.invalid'",(u,)).fetchone()
 db.execute('DELETE FROM documents WHERE author_id=%%s',(u,))
 from server.files import storage
 for row in db.execute('DELETE FROM files WHERE author_id=%%s RETURNING id',(u,)).fetchall(): (storage()/str(row['id'])).unlink(missing_ok=True)
 db.execute('DELETE FROM events WHERE workspace_id IN(SELECT id FROM workspaces WHERE owner_id=%%s)',(u,))
 for table in ('devices','sessions','memberships'):db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
"""
            % fixture["user"]
        )


if __name__ == "__main__":
    main()
