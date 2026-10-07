#!/usr/bin/env python3
"""Consistent, restic-encrypted server recovery. Run as the Docker host operator."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
VOLUMES = {
    "app": ("api", "/data"),
    "service-keys": ("api", "/service-keys"),
    "backups": ("rest", "/data"),
    "tls": ("web", "/data"),
    "tls-config": ("web", "/config"),
}


def run(args, *, cwd=ROOT, output=None, input=None, env=None):
    result = subprocess.run(
        args, cwd=cwd, stdin=input, stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, env=env
    )
    if result.returncode:
        # Credentials and repository URLs may occur in subprocess diagnostics.
        raise RuntimeError(
            f"{Path(args[0]).name} failed (exit {result.returncode}). Check access and free space; existing data was not removed."
        )
    return result.stdout.decode().strip() if output is None else ""


def compose(*args, root=ROOT, output=None, input=None):
    return run(["docker", "compose", *args], cwd=root, output=output, input=input)


def private(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("The password file must be a private regular file (mode 0600).")
    return path


def restic(args):
    key = private(args.password_file)
    repository = args.repository
    if any(c in repository for c in "\r\n"):
        raise ValueError("Invalid repository.")
    # Credentials belong in the restic environment/key file, never in a URL.
    parsed = urlsplit(repository.removeprefix("rest:"))
    if parsed.password or parsed.username and parsed.scheme in ("http", "https"):
        raise ValueError("Use RESTIC_REST_USERNAME / RESTIC_REST_PASSWORD instead of URL credentials.")
    env = dict(os.environ, RESTIC_REPOSITORY=repository, RESTIC_PASSWORD_FILE=str(key))
    return lambda *items, output=None: run([args.restic, *items], env=env, output=output)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def backup(args, *, keep_stopped=False):
    client = restic(args)
    if args.init:
        client("init")
    client("snapshots", "--json")  # Check credentials before stopping anything.
    if run(["git", "status", "--porcelain", "--untracked-files=no"]):
        raise ValueError("Commit tracked source changes before creating a recovery package.")
    commit = run(["git", "rev-parse", "HEAD"])
    ROOT.joinpath(".runtime").mkdir(mode=0o700, exist_ok=True)
    with ROOT.joinpath(".runtime/recovery.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        active = compose(
            "exec",
            "-T",
            "api",
            "python",
            "-c",
            "from server.db import connection; c=connection(); db=c.__enter__(); print(db.execute(\"SELECT count(*) AS n FROM tasks WHERE state IN ('running','device_running','pause_requested')\").fetchone()['n'])",
        )
        if int(active):
            raise ValueError("Wait for running tasks or pause them before server recovery backup.")
        with tempfile.TemporaryDirectory(prefix="lumen-recovery-", dir=ROOT / ".runtime") as temporary:
            bundle = Path(temporary) / "bundle"
            bundle.mkdir(mode=0o700)
            # Stop all writers, including incoming backup uploads. Database stays up for pg_dump.
            captured = False
            try:
                compose("stop", "web", "worker", "api", "rest")
                with (bundle / "database.dump").open("wb") as output:
                    compose("exec", "-T", "db", "pg_dump", "-U", "lumen", "-d", "lumen", "-Fc", output=output)
                for name, (service, path) in VOLUMES.items():
                    container = compose("ps", "-a", "-q", service)
                    if not container or "\n" in container:
                        raise ValueError("Expected exactly one container for " + service)
                    with (bundle / (name + ".tar")).open("wb") as output:
                        run(["docker", "cp", container + ":" + path + "/.", "-"], output=output)
                shutil.copyfile(ROOT / ".env", bundle / "server.env")
                (bundle / "server.env").chmod(0o600)
                with (bundle / "source.tar").open("wb") as output:
                    run(["git", "archive", "HEAD"], output=output)
                manifest = {
                    "format": 1,
                    "commit": commit,
                    "files": {p.name: digest(p) for p in bundle.iterdir()},
                }
                (bundle / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
                captured = True
            finally:
                if not keep_stopped or not captured:
                    compose("start", "rest", "api", "worker", "web")
            try:
                output = client(
                    "backup",
                    "--json",
                    "--tag",
                    "lumen-server-recovery",
                    "--host",
                    "lumen-server",
                    str(bundle),
                )
                client("check")
                snapshot = next(
                    json.loads(line)["snapshot_id"]
                    for line in output.splitlines()
                    if json.loads(line).get("message_type") == "summary"
                )
            except BaseException:
                if keep_stopped:
                    compose("start", "rest", "api", "worker", "web")
                raise
    print("Encrypted server recovery snapshot saved and repository checked.")
    return snapshot


def restore(args):
    client = restic(args)
    destination = Path(args.destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Restore destination must be empty. Existing installations are never overwritten.")
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="lumen-restore-", dir=destination.parent) as temporary:
        staging = Path(temporary)
        client("restore", args.snapshot, "--tag", "lumen-server-recovery", "--target", str(staging))
        manifests = list(staging.rglob("bundle/manifest.json"))
        if len(manifests) != 1:
            raise ValueError("Snapshot must contain exactly one server recovery bundle.")
        bundle = manifests[0].parent
        manifest = json.loads(manifests[0].read_text())
        expected = {"source.tar", "server.env", "database.dump", *(name + ".tar" for name in VOLUMES)}
        if manifest.get("format") != 1 or set(manifest.get("files", {})) != expected:
            raise ValueError("Unsupported or incomplete recovery package.")
        for name, expected_digest in manifest["files"].items():
            item = bundle / name
            if item.is_symlink() or not item.is_file() or digest(item) != expected_digest:
                raise ValueError("Recovery package integrity failed.")
        with tarfile.open(bundle / "source.tar") as archive:
            archive.extractall(destination, filter="data")
        run(["git", "init", "-q"], cwd=destination)
        run(["git", "add", "--all"], cwd=destination)
        run(
            [
                "git",
                "-c",
                "user.name=Lumen Recovery",
                "-c",
                "user.email=recovery@localhost",
                "commit",
                "-qm",
                "Restore source " + manifest["commit"],
            ],
            cwd=destination,
        )
        shutil.copyfile(bundle / "server.env", destination / ".env")
        (destination / ".env").chmod(0o600)
        # Compose project names are independent of paths; never touch existing volumes.
        project = args.project
        if not project or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in project):
            raise ValueError("Use a unique lowercase project name.")
        found = run(
            ["docker", "volume", "ls", "-q", "--filter", "label=com.docker.compose.project=" + project]
        )
        containers = run(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project])
        if found or containers:
            raise ValueError("This Compose project already has data. Choose a fresh project name.")

        def dc(*items, **kwargs):
            return compose("-p", project, *items, root=destination, **kwargs)

        # The restored .env retains the original origin/TLS identity and must be reviewed before start.
        dc("build")
        dc("create", "db", "api", "worker", "rest", "web")
        for name, (service, path) in VOLUMES.items():
            if name == "service-keys" and not (bundle / "service-keys.tar").exists():
                continue  # Recovery packages predating delegated service access contain no service keys.
            container = dc("ps", "-a", "-q", service)
            with (bundle / (name + ".tar")).open("rb") as source:
                run(["docker", "cp", "-a", "-", container + ":" + path], cwd=destination, input=source)
        dc("up", "-d", "--wait", "db")
        dc(
            "exec",
            "-T",
            "db",
            "psql",
            "-U",
            "lumen",
            "-d",
            "lumen",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "CREATE ROLE lumen_app NOLOGIN NOSUPERUSER NOBYPASSRLS",
        )
        with (bundle / "database.dump").open("rb") as source:
            dc(
                "exec",
                "-T",
                "db",
                "pg_restore",
                "-U",
                "lumen",
                "-d",
                "lumen",
                "--exit-on-error",
                input=source,
            )
        # Persist project selection for later operator commands.
        with (destination / ".env").open("a") as config:
            config.write("\nCOMPOSE_PROJECT_NAME=" + project + "\n")
        print(
            "Server restored, application stopped. Review .env, then run docker compose up -d --wait in the destination."
        )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restic", default="restic")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--password-file", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("backup")
    save.add_argument("--init", action="store_true")
    load = commands.add_parser("restore")
    load.add_argument("--destination", required=True)
    load.add_argument("--snapshot", default="latest")
    load.add_argument("--project", required=True)
    args = parser.parse_args()
    try:
        (backup if args.command == "backup" else restore)(args)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
