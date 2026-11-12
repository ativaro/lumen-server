"""Real native Vault backup/restore against local Compose; disposable account and synthetic files only.

Run with Lumen's PySide Python; optional first argument is the desktop repository.
"""

import base64
import json
import os
from pathlib import Path
import subprocess
import ssl
import sys
import tempfile
import urllib.request
import urllib.error
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "lumen-search-qml"
sys.path.insert(0, str(DESKTOP / "files"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"


def container(code):
    return subprocess.check_output(
        ["docker", "compose", "exec", "-T", "api", "python", "-"], input=code.encode(), cwd=ROOT
    )


def main():
    import backup_setup as setup
    import lumen_connect as connector
    from lumen_jobs import Job
    from tools_data import Library
    from test_backup_setup import broker
    import vault_data as vault
    import vault_targets

    fixture = json.loads(
        container("""import json,secrets,uuid
from server.db import connection
""" + (Path(__file__).resolve().parents[1] / "tests/accounts.py").read_text() + """
from server.devices import issue_device
with connection() as db:
 user=create_user('vault-'+uuid.uuid4().hex+'@test.invalid','Synthetic Vault Check',secrets.token_urlsafe(32),db=db)
 device=issue_device(db,user['id'],'Synthetic Vault Desktop')
 session,csrf=new_session(db,user['id'])
 print(json.dumps({'user_id':str(user['id']),'session':session,'csrf':csrf,**device},default=str))
""")
    )
    config = dict(
        server="https://localhost:18443",
        device_id=fixture["id"],
        token=fixture["token"],
        backup_token=fixture["backup_token"],
    )
    try:
        with tempfile.TemporaryDirectory(prefix="lumen-vault-server-check-") as folder:
            root = Path(folder)
            with patch.object(connector, "CONFIG", root / "connection.json"):
                connector.save_private(connector.CONFIG, json.dumps(config))
                source = root / "source"
                source.mkdir()
                content = os.urandom(1024)
                (source / "synthetic.txt").write_bytes(content)
                native = root / "native"
                native.mkdir(mode=0o700)
                entry = broker(
                    native,
                    [
                        ["create", "SYNTHETIC MASTER LONG"],
                        ["put", "", "Title", "Synthetic entry", "Password", "SYNTHETIC SECRET"],
                    ],
                )[1][0]
                app = dict(
                    app="vault",
                    path=str(native),
                    slot="native-vault",
                    kind="native-vault",
                    title="Synthetic Vault",
                )
                inventory = dict(files=[], lumen=[], vault=[dict(path=str(native))])
                keys = {}

                def keyring(_namespace, identity, value=None):
                    if value is not None:
                        keys[identity] = value
                    return keys[identity]

                job = Job(lambda _: None)
                library = Library("vault", root / "tools")
                target = vault_targets.available()[0]["server_target"]
                # An empty trust store must reject the same live endpoint.
                with patch.object(
                    connector, "tls_context", return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ):
                    try:
                        vault_targets.probe(target)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Untrusted TLS certificate accepted")
                destination = vault_targets.probe(target)
                assert not destination["existing"]
                request = dict(
                    title="Synthetic HTTPS",
                    repository=destination["path"],
                    server_target=target,
                    groups=dict(files=[str(source)], vault=[str(native)]),
                    password="synthetic-independent-backup-key",
                    recovery_confirmed=True,
                    interval=0,
                )
                with (
                    patch("vault_data.secret", side_effect=keyring),
                    patch.object(setup, "inventory", return_value=inventory),
                    patch("interop_vault.discover_sources", return_value=[app]),
                    patch("vault_data.schedule"),
                ):
                    identity = setup.configure(library, request, job)["id"]
                    result = setup.finish_setup(library, identity, job)
                    assert result["verified"] and library.get(identity)["last_restore_probe"]
                    assert not library.get(identity)["server_report_pending"]
                    with patch.object(
                        vault_targets,
                        "report_complete",
                        side_effect=RuntimeError("Synthetic receipt failure"),
                    ):
                        assert vault.run(library, identity, "backup", job)["snapshot_id"]
                    assert library.get(identity)["server_report_pending"]
                    vault.run(library, identity, "check", job, full=True)
                    plan = library.get(identity)

                    # A lost/revoked desktop can be recovered onto a newly paired device.
                    def api(path, body):
                        req = urllib.request.Request(
                            config["server"] + "/api" + path,
                            data=json.dumps(body).encode(),
                            headers={
                                "Origin": config["server"],
                                "X-Lumen-CSRF": fixture["csrf"],
                                "Cookie": "lumen_session=" + fixture["session"],
                                "Content-Type": "application/json",
                            },
                        )
                        with urllib.request.urlopen(req, context=connector.tls_context(config)) as response:
                            return json.load(response)

                    new = api("/devices", {"name": "Fresh recovery desktop"})
                    api("/backups/" + config["device_id"] + "/recovery", {"target_device": new["id"]})
                    fresh_config = dict(
                        config, device_id=new["id"], token=new["token"], backup_token=new["backup_token"]
                    )
                    connector.save_private(connector.CONFIG, json.dumps(fresh_config))
                    assert len(vault_targets.available()) == 2
                    # A fresh plan/keyring adopts the repository without changing its contents.
                    fresh = Library("vault", root / "fresh-client")
                    adopted = setup.configure(fresh, dict(request, adopt=True), job)["id"]
                    snapshots = vault.run(fresh, adopted, "snapshots", job)
                    restore = root / "restore"
                    restore.mkdir()
                    restored = Path(
                        vault.run(
                            fresh,
                            adopted,
                            "restore",
                            job,
                            snapshot=snapshots[0]["id"],
                            destination=str(restore),
                        )
                    )
                    assert next(restored.rglob("synthetic.txt")).read_bytes() == content
                    native_copy = next(restored.rglob("native-vault"))
                    assert broker(
                        native_copy, [["open", "SYNTHETIC MASTER LONG"], ["get", entry, "Password"]]
                    )[1] == ["SYNTHETIC SECRET"]
                    assert (native_copy / "vault.kdbx").read_bytes() == (native / "vault.kdbx").read_bytes()
                    for secret in (config["token"], config["backup_token"], request["password"]):
                        assert secret.encode() not in library.db.read_bytes()
                    keys[adopted] = "wrong key"
                    try:
                        vault.run(fresh, adopted, "snapshots", job)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Wrong key accepted")
                    connector.save_private(connector.CONFIG, json.dumps(config))
                    library.update(identity, repository_id="0" * 64)
                    try:
                        vault.run(library, identity, "backup", job)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Changed repository accepted")
                    library.update(identity, repository_id=plan["repository_id"])
                    auth = base64.b64encode(
                        (config["device_id"] + ":" + config["backup_token"]).encode()
                    ).decode()
                    url = destination["path"][5:]
                    for method, path, body in [
                        ("DELETE", "snapshots/" + snapshots[0]["id"], None),
                        ("POST", "config", b"overwrite"),
                    ]:
                        req = urllib.request.Request(
                            url + path, method=method, data=body, headers={"Authorization": "Basic " + auth}
                        )
                        try:
                            urllib.request.urlopen(req, context=connector.tls_context(config))
                        except urllib.error.HTTPError as error:
                            assert error.code == 403
                            error.close()
                        else:
                            raise AssertionError("Append-only protection failed")
                    container(
                        "from server.db import connection\nfrom uuid import UUID\nwith connection() as db: db.execute('UPDATE devices SET revoked=true WHERE id=%s',(UUID("
                        + repr(config["device_id"])
                        + "),))\n"
                    )
                    try:
                        vault_targets.probe(target)
                    except ValueError:
                        pass
                    else:
                        raise AssertionError("Revoked device accepted")
        print(
            "PASS: native HTTPS setup, encrypted files + KDBX, restore probe, fresh-plan full restore, wrong key/repository, append-only, revocation, secret-free plan."
        )
    finally:
        container(
            """from server.db import connection
from uuid import UUID
with connection() as db:
 uid=UUID(%r)
 row=db.execute('SELECT email FROM users WHERE id=%%s',(uid,)).fetchone()
 assert row and row['email'].startswith('vault-') and row['email'].endswith('@test.invalid')
 for table in ('backup_recovery','device_pairings','devices','sessions','memberships'):
  db.execute('DELETE FROM '+table+' WHERE user_id=%%s',(uid,))
 db.execute('DELETE FROM workspaces WHERE owner_id=%%s',(uid,))
 db.execute('DELETE FROM users WHERE id=%%s',(uid,))
"""
            % fixture["user_id"]
        )
        # Exact random test account owns this path; never touch other repository data.
        from uuid import UUID

        uid = str(UUID(fixture["user_id"]))
        subprocess.run(
            ["docker", "compose", "exec", "-T", "rest", "rm", "-rf", "--", "/data/" + uid],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )


if __name__ == "__main__":
    main()
