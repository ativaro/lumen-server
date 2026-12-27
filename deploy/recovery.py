#!/usr/bin/env python3
"""Consistent, restic-encrypted server recovery. Run as the Docker host operator."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import struct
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


def run(args, *, cwd=ROOT, output=None, input=None, env=None, reserve_bytes=0):
    if output is not None and reserve_bytes:
        # Stop the child before its output can consume the recovery scratch reserve.
        process = subprocess.Popen(args, cwd=cwd, stdin=input, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        try:
            while block := process.stdout.read(1024**2):
                if shutil.disk_usage(Path(output.name).parent).free - len(block) < reserve_bytes:
                    raise ValueError("Not enough scratch space; recovery reserve was preserved.")
                output.write(block)
            code = process.wait()
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            process.stdout.close()
        if code:
            raise RuntimeError(f"{Path(args[0]).name} failed (exit {code}). Check access and free space; existing data was not removed.")
        return ""
    result = subprocess.run(
        args, cwd=cwd, stdin=input, stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, env=env
    )
    if result.returncode:
        # Credentials and repository URLs may occur in subprocess diagnostics.
        raise RuntimeError(
            f"{Path(args[0]).name} failed (exit {result.returncode}). Check access and free space; existing data was not removed."
        )
    return result.stdout.decode().strip() if output is None else ""


def compose(*args, root=ROOT, output=None, input=None, reserve_bytes=0):
    return run(["docker", "compose", *args], cwd=root, output=output, input=input, reserve_bytes=reserve_bytes)


def host_networks():
    routes = Path("/proc/net/route")
    if not routes.exists():
        raise ValueError("Automatic proxy allocation must run on the Linux Docker host.")
    result = []
    for line in routes.read_text().splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or not int(fields[3], 16) & 1 or int(fields[7], 16) == 0:
            continue
        address = socket.inet_ntoa(struct.pack("=I", int(fields[1], 16)))
        mask = socket.inet_ntoa(struct.pack("=I", int(fields[7], 16)))
        result.append(ipaddress.ip_network((address, mask), strict=False))
    return result


def proxy_network():
    identities = run(["docker", "network", "ls", "-q"]).splitlines()
    networks = json.loads(run(["docker", "network", "inspect", *identities])) if identities else []
    used = [ipaddress.ip_network(item["Subnet"]) for network in networks
            for item in network.get("IPAM", {}).get("Config") or [] if item.get("Subnet")]
    used.extend(host_networks())
    for subnet in ipaddress.ip_network("172.16.0.0/12").subnets(new_prefix=29):
        if any(subnet.overlaps(old) for old in used if old.version == 4):
            continue
        proxy, api = str(subnet[2]), str(subnet[3])
        return {"networks": {"proxy": {"internal": True, "ipam": {"config": [{"subnet": str(subnet)}]}}},
                "services": {"api": {"environment": {"FORWARDED_ALLOW_IPS": proxy}, "networks": {"proxy": {"ipv4_address": api}}},
                             "web": {"networks": {"proxy": {"ipv4_address": proxy}}}}}
    raise ValueError("No free private proxy subnet. Review Docker network allocation before restoring.")


def save_override(root, values):
    path = root / "compose.override.yaml"
    current = json.loads(path.read_text()) if path.exists() else {}
    def merge(target, source):
        for key, value in source.items():
            if isinstance(value, dict):
                merge(target.setdefault(key, {}), value)
            else:
                target[key] = value
    merge(current, values)
    path.write_text(json.dumps(current, indent=2) + "\n")
    path.chmod(0o600)
    exclude = root / ".git/info/exclude"
    if exclude.exists() and "/compose.override.yaml" not in exclude.read_text().splitlines():
        with exclude.open("a") as stream:
            stream.write("\n/compose.override.yaml\n")


def backup_size():
    total = int(compose("exec", "-T", "db", "psql", "-U", "lumen", "-d", "lumen", "-Atc", "SELECT pg_database_size(current_database())"))
    for service, path in VOLUMES.values():
        total += int(compose("exec", "-T", service, "du", "-sk", path).split()[0]) * 1024
    for name in run(["git", "ls-files", "-z"]).split("\0"):
        path = ROOT / name
        if name and path.is_file():
            total += path.stat().st_size
    return total + 16 * 1024**2  # Tar headers and small recovery metadata.


def leave_out(path, folder):
    """Cuts `folder` out of the tar file at `path`, in place; every other member stays byte for byte.

    GNU tar's own --delete leaves a broken file on what `docker cp` writes."""
    with tarfile.open(path) as archive:
        members = archive.getmembers()
        ends = [member.offset for member in members[1:]] + [archive.offset]
    with path.open("r+b") as stream:
        written = 0
        for member, end in zip(members, ends):
            if (member.name.removeprefix("./") + "/").startswith(folder + "/"):
                continue
            for start in range(member.offset, end, 1024**2):
                stream.seek(start)
                block = stream.read(min(1024**2, end - start))
                stream.seek(written)
                stream.write(block)
                written += len(block)
        stream.truncate(written)
        stream.seek(written)
        stream.write(bytes(1024))  # The end of a tar file.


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
            "db",
            "psql",
            "-X",
            "-At",
            "-U",
            "lumen",
            "-d",
            "lumen",
            "-c",
            "SELECT count(*) FROM tasks WHERE state IN ('running','device_running','pause_requested')",
        )
        if int(active):
            raise ValueError("Wait for running tasks or pause them before server recovery backup.")
        scratch = Path(getattr(args, "scratch_dir", None) or os.getenv("LUMEN_RECOVERY_SCRATCH") or ROOT / ".runtime").resolve(strict=True)
        space = shutil.disk_usage(scratch)
        reserve = max(1024**3, space.total // 20)
        if space.free < backup_size() + reserve:
            raise ValueError("Not enough scratch space for the recovery copy and reserve. Choose --scratch-dir on a larger disk.")
        with tempfile.TemporaryDirectory(prefix="lumen-recovery-", dir=scratch) as temporary:
            bundle = Path(temporary) / "bundle"
            bundle.mkdir(mode=0o700)
            # Stop all writers, including incoming backup uploads. Database stays up for pg_dump.
            # code-runtime and worker use api's network: all three stop and start together.
            captured = False
            try:
                compose("stop", "web", "worker", "code-runtime", "api", "rest")
                with (bundle / "database.dump").open("wb") as output:
                    compose("exec", "-T", "db", "pg_dump", "-U", "lumen", "-d", "lumen", "-Fc", output=output, reserve_bytes=reserve)
                for name, (service, path) in VOLUMES.items():
                    container = compose("ps", "-a", "-q", service)
                    if not container or "\n" in container:
                        raise ValueError("Expected exactly one container for " + service)
                    with (bundle / (name + ".tar")).open("wb") as output:
                        run(["docker", "cp", container + ":" + path + "/.", "-"], output=output, reserve_bytes=reserve)
                # Lumen loads the engine again from its makers: it is no part of a recovery copy.
                leave_out(bundle / "app.tar", "code-runtime/engine")
                shutil.copyfile(ROOT / ".env", bundle / "server.env")
                (bundle / "server.env").chmod(0o600)
                with (bundle / "source.tar").open("wb") as output:
                    run(["git", "archive", "HEAD"], output=output, reserve_bytes=reserve)
                manifest = {
                    "format": 1,
                    "commit": commit,
                    "files": {p.name: digest(p) for p in bundle.iterdir()},
                }
                (bundle / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
                captured = True
            finally:
                if not keep_stopped or not captured:
                    compose("start", "rest", "api", "code-runtime", "worker", "web")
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
                    compose("start", "rest", "api", "code-runtime", "worker", "web")
                raise
    print("Encrypted server recovery snapshot saved and repository checked.")
    return snapshot


@contextmanager
def empty_destination(destination):
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(destination.iterdir()):
            raise ValueError("Restore destination must be empty. Existing installations are never overwritten.")
        yield
    finally:
        os.close(directory)


def require_empty_engine():
    # A new project name can still point at a Docker host that holds the old installation.
    if run(["docker", "ps", "-aq"]) or run(["docker", "volume", "ls", "-q"]):
        raise ValueError("Restore requires a fresh Docker host with no containers or volumes.")


def restore(args):
    client = restic(args)
    destination = Path(args.destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError("Restore destination must be empty. Existing installations are never overwritten.")
    project = args.project
    if not project or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in project):
        raise ValueError("Use a unique lowercase project name.")
    require_empty_engine()
    with empty_destination(destination), tempfile.TemporaryDirectory(prefix="lumen-restore-", dir=destination.parent) as temporary:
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
        if any(destination.iterdir()):
            raise ValueError("Restore destination changed while reading the backup.")
        with tarfile.open(bundle / "source.tar") as archive:
            archive.extractall(destination, filter="data")
        run(["git", "init", "-q"], cwd=destination)
        with (destination / ".git/info/exclude").open("a") as exclude:
            exclude.write("\n/compose.override.yaml\n")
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
        require_empty_engine()
        save_override(destination, getattr(args, "proxy_network", None) or proxy_network())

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
            "-c",
            # A guest's requests (migration 360); harmless before a package that knows it.
            "CREATE ROLE lumen_guest NOLOGIN NOSUPERUSER NOBYPASSRLS",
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
    save.add_argument("--scratch-dir", help="Existing directory for the bounded recovery copy; otherwise LUMEN_RECOVERY_SCRATCH or .runtime.")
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
