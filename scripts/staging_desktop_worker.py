"""One process per isolated desktop: use native sync implementations without host control."""

import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4, uuid5
from staging_desktop_simulator import ROOT, check_profile


def run(native, action, values):
    home = Path.home()
    if Path.cwd() != home or os.environ.get("XDG_CONFIG_HOME") != str(home / "config"):
        raise ValueError("Isoliertes Testprofil fehlt.")
    sys.path[:0] = [str(ROOT / "desktop"), native]
    import lumen_connect as connector

    config = connector.read_config()
    check_profile(config)
    user = {} if action in ("edit-offline", "observe") else connector.request(config, "/bridge/me")
    if user and (str(user["id"]) != values["account_id"] or str(user["device_id"]) != config["device_id"]):
        raise ValueError("Geräteidentität gehört nicht zum Simulator-Konto.")
    from tools_data import Library
    from projects_data import Projects
    from lumen_store import Store
    from wissen_data import Notebook
    import projects_sync
    import drive_sync
    import wissen_sync

    library = Library("workbench")
    Projects(library)
    book = Notebook(Store(home / "store"), home / "Notes", create=True)
    drive = home / "Drive-v3"
    drive.mkdir(exist_ok=True)
    def sync_drive():
        for selected in drive_sync.read()['roots']:
            if selected['enabled'] and selected.get('folder') and Path(selected['path']) == drive:
                drive_sync.synchronize(selected['id'])

    if action == "seed":
        tag = values["tag"]
        project = library.create("Lumen Simulator " + tag, notes="Desktop " + tag)
        projects_sync.configure(library, True, project=project)
        note = book.create("Lumen Simulator " + tag, "Desktop " + tag)
        (drive / ("simulator-" + tag + ".txt")).write_text("Desktop " + tag)
        projects_sync.synchronize(library)
        wissen_sync.sync(book)
        sync_drive()
        return dict(project=str(UUID(project)), note=book.read(note["path"])["note_id"], tag=tag)
    if action in ("edit-offline", "observe"):
        note = next(n for n in book.scan()["notes"] if n["note_id"] == values["note"])
        if action == "edit-offline":
            current = book.read(note["path"])
            book.write(current["path"], "# Lumen Simulator\n\nOffline " + values["tag"], current["hash"])
            (drive / ("simulator-" + values["tag"] + ".txt")).write_text("Offline " + values["tag"])
            return {"edited_without_network": True}
        project = library.get(UUID(values["project"]).hex)
        return dict(
            project=project["notes"],
            note=book.read(note["path"])["text"],
            drive=(drive / ("simulator-" + values["tag"] + ".txt")).read_text(),
            notes=[book.read(n["path"])["text"] for n in book.scan()["notes"]],
        )
    if action == "backup":
        return backup(connector, config, home, values)
    if action == "vault":
        return vault(home, values)
    if action == "disconnect":
        return connector.disconnect(config)
    if action == "setup":
        projects_sync.configure(library, True, all_projects=True)
        info = wissen_sync.sync_info(book)
        wissen_sync.sync_config(book, info["scope"], True)
        if not any(Path(row["path"]) == drive and row.get("folder") for row in drive_sync.read()["roots"]):
            folder = str(uuid5(UUID(user['id']), 'lumen-staging-simulator-drive-v3'))
            connector.request(config, '/bridge/drive/folders', dict(id=folder, name='Lumen Simulator Drive v3'))
            drive_sync.configure(str(drive), folder)
        return {"ready": True}
    if action == "tick":
        connector.request(
            config,
            "/bridge/inventory",
            dict(
                connector="simulator-1",
                os="Lumen Staging Simulator · synthetisch",
                architecture="virtual",
                lumen="synthetic",
                supported=["system_snapshot"],
                status_access=True,
            ),
        )
        from datetime import datetime, timezone

        connector.system_snapshot = lambda: dict(
            measured=datetime.now(timezone.utc).isoformat(),
            cpu=12.5,
            cores=4,
            memory_total=8589934592,
            memory_used=2147483648,
            disk_total=107374182400,
            disk_used=21474836480,
            receive=1024,
            send=512,
        )
        for request in connector.request(config, "/bridge/actions"):
            if request.get("app") == "system_snapshot":
                connector.snapshot_request(config, request["id"])
        projects_sync.synchronize(library)
        sync_drive()
        result = wissen_sync.sync(book)
        return {"online": True, "note_conflicts": result.get("conflicts", [])}
    raise ValueError("Unbekannter Simulatorauftrag.")


def backup(connector, config, home, values):
    import subprocess
    import tempfile
    import secrets

    key = connector.ROOT / "backup.key"
    if not key.exists():
        connector.save_private(key, secrets.token_urlsafe(32))
    env = dict(
        os.environ,
        RESTIC_REPOSITORY="rest:" + config["server"] + "/backup/" + config["device_id"] + "/",
        RESTIC_PASSWORD_FILE=str(key),
        RESTIC_REST_USERNAME=config["device_id"],
        RESTIC_REST_PASSWORD=config["backup_token"],
    )

    def restic(*args):
        result = subprocess.run(
            [str(ROOT / ".runtime/restic"), "--option", "rest.connections=1", *args], env=env, cwd=home, capture_output=True, timeout=100
        )
        if result.returncode:
            raise RuntimeError("Restic " + args[0] + " fehlgeschlagen")
        return result.stdout

    marker = home / "backup-initialized"
    if not marker.exists():
        restic("init")
        marker.touch(mode=0o600)
    source = home / "Backup"
    source.mkdir(exist_ok=True)
    payload = "Synthetic backup " + values["tag"]
    (source / "sample.txt").write_text(payload)
    with tempfile.TemporaryDirectory(dir=home, prefix="restore-") as restored:
        for op, args in [
            ("backup", ["backup", "--tag", values["tag"], "Backup"]),
            ("check", ["check", "--read-data"]),
            ("restore", ["restore", "latest", "--tag", values["tag"], "--target", restored]),
        ]:
            report = dict(run=str(uuid4()), operation=op, state="running", full_check=op == "check")
            connector.request(config, "/bridge/backup-status", report)
            try:
                restic(*args)
                if op == "restore":
                    assert (Path(restored) / "Backup/sample.txt").read_text() == payload
            except Exception:
                connector.request(
                    config, "/bridge/backup-status", {**report, "state": "failed", "error": "client"}
                )
                raise
            connector.request(config, "/bridge/backup-status", {**report, "state": "completed"})
    return {"backup": True, "full_check": True, "restored_content_matches": True}


def broker(native, root, commands):
    """Frames for the desktop's synthetic Vault laboratory broker (laboratory-only mode)."""
    import struct
    import subprocess

    frames = bytearray()
    for fields in [*commands, ["shutdown"]]:
        payload = struct.pack(">I", len(fields))
        for field in fields:
            data = field.encode()
            payload += struct.pack(">I", len(data)) + data
        frames += struct.pack(">I", len(payload)) + payload
    result = subprocess.run(
        [str(native / "vault-lab/bin/lumen-vault-lab-broker"), "--laboratory-only", str(root)],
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


def vault(home, values):
    import hashlib
    import vault_sync
    native = Path(values["broker_root"])
    root = home / "data/lumen-vault-lab"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    password = "LUMEN SIMULATOR SYNTHETIC VAULT ONLY"

    def execute(op, **args):
        return vault_sync.execute(dict(root=str(root), op=op, **args))

    if values["mode"] == "upload":
        if not (root / "vault.kdbx").exists():
            broker(native, root, [["create", password]])
        broker(
            native,
            root,
            [
                ["open", password],
                ["put", "", "Title", "Simulator " + values["tag"], "Password", "SYNTHETIC-" + values["tag"]],
            ],
        )
        info = execute("info")
        current = next((v["id"] for v in info["versions"] if v["current"]), "")
        result = execute(
            "upload", scope=info["scope"], local_hash=info["local_hash"], id=str(uuid4()), expected=current
        )
        assert result["applied"]
        return {"id": result["version"]["id"], "sha256": result["version"]["sha256"]}
    info = execute("info")
    result = execute("download", scope=info["scope"], id=values["id"], sha256=values["sha256"])
    assert hashlib.sha256(Path(result["path"]).read_bytes()).hexdigest() == values["sha256"]
    if (root / "vault.kdbx").exists():
        broker(
            native,
            root, [["open", password], ["adopt-sync", result["path"], values["sha256"], info["local_hash"]]]
        )
    else:
        broker(native, root, [["restore-sync", result["path"], password, values["sha256"]]])
    rows = broker(native, root, [["open", password], ["list"]])[1]
    assert "Simulator " + values["tag"] in rows
    return {"encrypted_transfer": True, "opened_restored_kdbx": True}


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[1], sys.argv[2], json.load(sys.stdin)), ensure_ascii=False))
    except Exception as error:
        # No native exception text: a failed transport may contain sensitive server data.
        print(json.dumps({"error": type(error).__name__, "http": getattr(error, "code", None)}))
        sys.exit(1)
