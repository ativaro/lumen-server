"""Two synthetic native KDBX profiles, installed transport, verified real HTTPS."""

import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
NATIVE = Path.home() / ".local/share/lumen"


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def broker(root, commands):
    frames = bytearray()
    for fields in [*commands, ["shutdown"]]:
        payload = struct.pack(">I", len(fields))
        for field in fields:
            data = field.encode()
            payload += struct.pack(">I", len(data)) + data
        frames += struct.pack(">I", len(payload)) + payload
    result = subprocess.run(
        [str(NATIVE / "vault-lab/bin/lumen-vault-lab-broker"), "--laboratory-only", str(root)],
        input=frames,
        capture_output=True,
        timeout=45,
    )
    assert result.returncode == 0, "Synthetic broker failed"
    remaining = result.stdout
    replies = []
    while remaining:
        size = struct.unpack(">I", remaining[:4])[0]
        frame = remaining[4 : 4 + size]
        remaining = remaining[4 + size :]
        count = struct.unpack(">I", frame[:4])[0]
        frame = frame[4:]
        fields = []
        for _ in range(count):
            size = struct.unpack(">I", frame[:4])[0]
            fields.append(frame[4 : 4 + size].decode())
            frame = frame[4 + size :]
        assert fields[0] == "ok", "Synthetic broker operation rejected"
        replies.append(fields[1:])
    return replies


def main():
    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
from server.devices import issue_device
with connection() as db:
 u=create_user('vault-sync-'+uuid.uuid4().hex+'@test.invalid','Vault sync test',secrets.token_urlsafe(32),db=db)
 devices=[issue_device(db,u['id'],'Synthetic vault '+str(i),capabilities=['vault_sync']) for i in range(2)]
 print(json.dumps(dict(user=str(u['id']),devices=devices),default=str))
""")
    )
    try:
        with tempfile.TemporaryDirectory(prefix="lumen-vault-sync-") as tmp:
            roots = []
            envs = []
            password = "SYNTHETIC VAULT SYNC MASTER ONLY"
            for i, d in enumerate(fixture["devices"]):
                root = Path(tmp) / str(i) / "lumen-vault-lab"
                root.mkdir(mode=0o700, parents=True)
                roots.append(root)
                config = root / "config/lumen-server/connection.json"
                config.parent.mkdir(parents=True)
                config.write_text(
                    json.dumps(
                        dict(
                            server="https://localhost:18443",
                            token=d["token"],
                            ca_file=str(ROOT / ".runtime/server-ca.crt"),
                        )
                    )
                )
                config.chmod(0o600)
                envs.append(
                    dict(
                        os.environ,
                        XDG_CONFIG_HOME=str(root / "config"),
                        XDG_DATA_HOME=str(root.parent),
                        PYTHONPATH=str(NATIVE / "files"),
                    )
                )

            def native(i, op, **args):
                result = subprocess.run(
                    [sys.executable, str(NATIVE / "files/vault_sync.py")],
                    input=json.dumps(dict(root=str(roots[i]), op=op, **args)),
                    text=True,
                    capture_output=True,
                    env=envs[i],
                    timeout=45,
                )
                if result.returncode:
                    raise RuntimeError(result.stderr)
                return json.loads(result.stdout)

            def background(i):
                subprocess.run(
                    [sys.executable, "-c", "import lumen_connect; lumen_connect.sync_vault()"],
                    env=envs[i],
                    check=True,
                    capture_output=True,
                    timeout=50,
                )
                return native(i, "auto-status")

            a, b = roots
            entry = broker(
                a,
                [
                    ["create", password],
                    ["put", "", "Title", "Synthetic login", "Password", "LOCAL-CANARY-SECRET"],
                ],
            )[1][0]
            first = native(0, "info")
            assert first["versions"] == []
            upload_id = str(uuid4())
            uploaded = native(
                0, "upload", scope=first["scope"], local_hash=first["local_hash"], id=upload_id, expected=""
            )
            assert uploaded["applied"]
            replay = native(
                0, "upload", scope=first["scope"], local_hash=first["local_hash"], id=upload_id, expected=""
            )
            assert replay["version"]["id"] == upload_id
            second = native(1, "info")
            download = native(
                1, "download", scope=second["scope"], id=upload_id, sha256=uploaded["version"]["sha256"]
            )
            broker(b, [["restore-sync", download["path"], password, download["sha256"]]])
            # Both independently edit after receiving the same server version.
            broker(
                a,
                [
                    ["open", password],
                    ["put", entry, "Title", "Synthetic login", "Password", "DESKTOP-A-CANARY"],
                ],
            )
            broker(
                b,
                [
                    ["open", password],
                    ["put", entry, "Title", "Synthetic login", "Password", "DESKTOP-B-CANARY"],
                ],
            )
            # Independent KDBX writer: nested folders created on just one desktop.
            for operation in [
                ["mkdir", "Work"],
                ["mkdir", "Work/Servers"],
                ["mv", "Synthetic login", "Work/Servers"],
            ]:
                changed = subprocess.run(
                    ["keepassxc-cli", operation[0], "-q", str(a / "vault.kdbx"), *operation[1:]],
                    input=password + "\n",
                    text=True,
                    capture_output=True,
                    timeout=30,
                )
                assert changed.returncode == 0, "Synthetic group fixture creation failed"
            info_a = native(0, "info")
            info_b = native(1, "info")
            version_a = native(
                0,
                "upload",
                scope=info_a["scope"],
                local_hash=info_a["local_hash"],
                id=str(uuid4()),
                expected=upload_id,
            )
            assert version_a["applied"]
            version_b = native(
                1,
                "upload",
                scope=info_b["scope"],
                local_hash=info_b["local_hash"],
                id=str(uuid4()),
                expected=upload_id,
            )
            assert not version_b["applied"]
            info_b = native(1, "info")
            assert len(info_b["versions"]) == 3
            chosen = version_a["version"]
            incoming = native(1, "download", scope=info_b["scope"], id=chosen["id"], sha256=chosen["sha256"])
            before = (b / "vault.kdbx").read_bytes()
            merged = broker(
                b,
                [
                    ["open", password],
                    ["merge-sync", incoming["path"], incoming["sha256"], info_b["local_hash"]],
                ],
            )
            assert merged[1] == ["0", "1"], "Expected one preserved conflict"
            assert (
                b / ("sync-before-" + hashlib.sha256(before).hexdigest() + ".kdbx")
            ).read_bytes() == before
            rows = broker(b, [["open", password], ["list"]])[1]
            ids = rows[::6]
            assert len(ids) == 2, "Merge did not retain both entries"
            values = broker(b, [["open", password], *[["get", id, "Password"] for id in ids]])[1:-1]
            assert {row[0] for row in values} == {"DESKTOP-A-CANARY", "DESKTOP-B-CANARY"}
            collections = broker(b, [["open", password], *[["get", id, "LumenCollection"] for id in ids]])[
                1:-1
            ]
            assert {row[0] for row in collections} == {"", "Servers"}, "New group membership was lost"
            current = native(1, "info")
            repeated = broker(
                b,
                [
                    ["open", password],
                    ["merge-sync", incoming["path"], incoming["sha256"], current["local_hash"]],
                ],
            )
            assert repeated[1] == ["0", "0"], "Repeated merge created duplicates"
            current = native(1, "info")
            published = native(
                1,
                "upload",
                scope=current["scope"],
                local_hash=current["local_hash"],
                id=str(uuid4()),
                expected=chosen["id"],
            )
            assert published["applied"]
            current_a = native(0, "info")
            shared = native(
                0,
                "download",
                scope=current_a["scope"],
                id=published["version"]["id"],
                sha256=published["version"]["sha256"],
            )
            broker(
                a,
                [
                    ["open", password],
                    ["adopt-sync", shared["path"], shared["sha256"], current_a["local_hash"]],
                ],
            )
            assert len(broker(a, [["open", password], ["list"]])[1]) == 12
            # Background transfer with both brokers stopped: no window or unlock key.
            for i in (0, 1):
                info = native(i, "info")
                assert native(i, "auto-enable", scope=info["scope"])["enabled"]
            broker(
                a,
                [
                    ["open", password],
                    ["put", entry, "Title", "Background change", "Password", "BACKGROUND-CANARY"],
                ],
            )
            before_b = (b / "vault.kdbx").read_bytes()
            assert background(0)["reason"] == "checking"
            assert background(0)["reason"] == "published"
            background(0)
            assert len(native(0, "info")["versions"]) == 5
            assert background(1)["reason"] == "incoming"
            head = next(v for v in native(0, "info")["versions"] if v["current"])
            staged = b / ("sync-incoming-" + head["id"] + ".kdbx")
            assert hashlib.sha256(staged.read_bytes()).hexdigest() == head["sha256"]
            assert (b / "vault.kdbx").read_bytes() == before_b
            broker(
                b,
                [
                    ["open", password],
                    ["put", entry, "Title", "Parallel change", "Password", "LOCAL-PENDING-CANARY"],
                ],
            )
            assert background(1)["reason"] == "conflict"
            assert len(native(0, "info")["versions"]) == 5
            assert not native(1, "auto-disable")["enabled"]
            # Explicitly restore an earlier server version, preserving the displaced one.
            current = native(1, "info")
            old = native(
                1, "download", scope=current["scope"], id=upload_id, sha256=uploaded["version"]["sha256"]
            )
            broker(b, [["open", password], ["adopt-sync", old["path"], old["sha256"], current["local_hash"]]])
            assert any(
                "LOCAL-CANARY-SECRET" in row
                for row in broker(b, [["open", password], ["get", entry, "Password"]])
            )
            for file in Path(tmp).rglob("*.kdbx"):
                data = file.read_bytes()
                assert all(
                    value not in data
                    for value in [
                        password.encode(),
                        b"LOCAL-CANARY-SECRET",
                        b"DESKTOP-A-CANARY",
                        b"DESKTOP-B-CANARY",
                        b"BACKGROUND-CANARY",
                        b"LOCAL-PENDING-CANARY",
                    ]
                )
            container(
                "from server.db import connection\nfrom uuid import UUID\nwith connection() as db:db.execute('UPDATE devices SET revoked=true WHERE id=%s',(UUID("
                + repr(fixture["devices"][1]["id"])
                + "),))"
            )
            try:
                native(1, "info")
            except RuntimeError:
                pass
            else:
                raise AssertionError("Revoked device accepted")
            assert len(native(0, "info")["versions"]) == 5
            print(
                "PASS: installed native transport/broker; real HTTPS; two KDBX profiles; fresh restore, local entry/group merge, nested KeePassXC folders retained, both secrets retained, reopen/replay without duplicates, merged publication/adoption, history recovery, background publishing/receipt/reception with closed brokers, concurrent-edit preservation and revocation."
            )
    finally:
        container(
            """from server.db import connection
from uuid import UUID
u=UUID(%r)
with connection() as db:
 assert db.execute("SELECT 1 FROM users WHERE id=%%s AND email LIKE 'vault-sync-%%%%@test.invalid'",(u,)).fetchone()
 db.execute('DELETE FROM vault_versions WHERE user_id=%%s',(u,))
 for table in ('devices','sessions','memberships'):db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(u,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(u,))
 db.execute('DELETE FROM users WHERE id=%%s',(u,))
"""
            % fixture["user"]
        )


if __name__ == "__main__":
    main()
