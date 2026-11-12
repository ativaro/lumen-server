#!/usr/bin/env python3
"""Operator update: verified source, isolated restored volumes, health gate, recoverable switch."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from types import SimpleNamespace
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

import recovery

ROOT = recovery.ROOT
STATE = ROOT / ".runtime/update.json"


def record(state):
    STATE.parent.mkdir(mode=0o700, exist_ok=True)
    temporary = STATE.with_suffix(".new")
    with temporary.open("w") as output:
        json.dump(state, output)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, STATE)
    fd = os.open(STATE.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise ValueError("Download redirect must use HTTPS.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if urlsplit(req.full_url).netloc != urlsplit(newurl).netloc:
            redirected.remove_header("Authorization")
        return redirected


def source(location, checksum, target):
    if not re.fullmatch("[a-fA-F0-9]{64}", checksum):
        raise ValueError("Supply the trusted release SHA-256.")
    archive = target / "download.tar"
    if location.startswith("https://"):
        url = urlsplit(location)
        if url.username or url.password or url.fragment:
            raise ValueError("Do not place credentials in download URLs.")
        headers = {}
        if token := os.environ.get("LUMEN_DOWNLOAD_TOKEN"):
            headers["Authorization"] = "Bearer " + token
        with (
            build_opener(HTTPSHandler(), Redirects()).open(
                Request(location, headers=headers), timeout=60
            ) as response,
            archive.open("wb") as out,
        ):
            size = 0
            while block := response.read(1024 * 1024):
                size += len(block)
                if size > 512 * 1024**2:
                    raise ValueError("Release archive exceeds 512 MiB.")
                out.write(block)
    else:
        path = Path(location).resolve(strict=True)
        if not path.is_file() or path.stat().st_size > 512 * 1024**2:
            raise ValueError("Invalid release archive.")
        shutil.copyfile(path, archive)
    if recovery.digest(archive).lower() != checksum.lower():
        raise ValueError("Release checksum mismatch; current installation was not changed.")
    extracted = target / "source"
    extracted.mkdir(mode=0o700)
    with tarfile.open(archive) as package:
        members = package.getmembers()
        if sum(item.size for item in members) > 2 * 1024**3 or len(members) > 20000:
            raise ValueError("Release contents exceed limit.")
        for item in members:
            parts = Path(item.name).parts
            if (
                not (item.isfile() or item.isdir())
                or Path(item.name).is_absolute()
                or ".." in parts
                or any(p in (".env", ".git", ".runtime", "compose.override.yaml") for p in parts)
            ):
                raise ValueError("Unexpected path or link in release archive.")
        package.extractall(extracted, filter="data")
    children = list(extracted.iterdir())
    if not (extracted / "compose.yaml").exists() and len(children) == 1 and children[0].is_dir():
        extracted = children[0]
    if not all(
        (extracted / name).is_file()
        for name in ("compose.yaml", "deploy/Dockerfile", "server/app.py", "web/package-lock.json")
    ):
        raise ValueError("Incomplete Lumen Server release.")
    return extracted


def dc(root, *args):
    return recovery.compose(*args, root=root)


def recover():
    state = json.loads(STATE.read_text())
    target = Path(state["destination"])
    if state["phase"] == "committed":
        dc(ROOT, "stop", "web", "worker", "api", "rest")
        dc(target, "up", "-d", "--wait", "--wait-timeout", "120")
        print("Committed version resumed. Active installation: " + str(target))
    else:
        # No new version was exposed: original volumes and original containers remain authoritative.
        containers = recovery.run(
            ["docker", "ps", "-q", "--filter", "label=com.docker.compose.project=" + state["project"]]
        ).splitlines()
        if containers:
            recovery.run(["docker", "stop", *containers])
        dc(ROOT, "start", "rest", "api", "worker", "web")
        state["phase"] = "rolled_back"
        record(state)
        print("Original installation resumed. Candidate data retained for diagnosis.")


def update(args):
    if STATE.exists() and json.loads(STATE.read_text())["phase"] != "rolled_back":
        raise ValueError(
            "An update record already exists. Run recover, then use the active installation for future updates."
        )
    destination = Path(args.destination).resolve()
    if destination.exists():
        raise ValueError("Update destination must not exist.")
    if ROOT == destination or ROOT in destination.parents:
        raise ValueError("Choose a separate installation directory outside the current source tree.")
    # Everything before this durable marker is read-only for the running installation.
    with tempfile.TemporaryDirectory(prefix="lumen-release-") as temporary:
        released = source(args.archive, args.sha256, Path(temporary))
        if recovery.run(["git", "status", "--porcelain", "--untracked-files=no"]):
            raise ValueError("Commit source changes before updating.")
        project = "lumen-update-" + uuid4().hex[:12]
        network = recovery.proxy_network()
        state = {
            "phase": "preparing",
            "destination": str(destination),
            "project": project,
            "sha256": args.sha256,
        }
        record(state)
        try:
            snapshot = recovery.backup(args, keep_stopped=True)
            state.update(phase="restoring", snapshot=snapshot)
            record(state)
            recovery.restore(
                SimpleNamespace(
                    **{
                        **vars(args),
                        "snapshot": snapshot,
                        "destination": str(destination),
                        "project": project,
                        "proxy_network": network,
                    }
                )
            )
            # Replace only tracked source. Environment and restored volumes stay untouched.
            tracked = recovery.run(["git", "ls-files", "-z"], cwd=destination).split("\0")
            for name in filter(None, tracked):
                path = destination / name
                if path.is_file() or path.is_symlink():
                    path.unlink()
            shutil.copytree(released, destination, dirs_exist_ok=True)
            # Distinct tags prevent candidate builds from changing the old installation's image names.
            recovery.save_override(destination, network)
            recovery.save_override(destination,
                    {
                        "services": {
                            "api": {"image": project + "-app"},
                            "worker": {"image": project + "-app"},
                            "web": {"image": project + "-web"},
                        }
                    }
            )
            recovery.run(["git", "add", "--all"], cwd=destination)
            recovery.run(
                [
                    "git",
                    "-c",
                    "user.name=Lumen Updater",
                    "-c",
                    "user.email=updater@localhost",
                    "commit",
                    "-qm",
                    "Install verified release " + args.sha256,
                ],
                cwd=destination,
            )
            dc(destination, "build")
            dc(destination, "up", "-d", "--wait", "--wait-timeout", "120", "api", "rest")
            # Migrations have run on copied data; no worker or public web endpoint has started.
            dc(
                destination,
                "exec",
                "-T",
                "api",
                "python",
                "-c",
                'import server.task_execution; import server.engine; from server.db import connection; c=connection(); db=c.__enter__(); assert db.execute("SELECT 1 AS ok").fetchone()["ok"] == 1',
            )
            dc(
                destination,
                "run",
                "--rm",
                "--no-deps",
                "web",
                "caddy",
                "validate",
                "--config",
                "/etc/caddy/Caddyfile",
                "--adapter",
                "caddyfile",
            )
            state["phase"] = "committed"
            record(state)  # Never roll back after public writes could become possible.
            dc(destination, "up", "-d", "--wait", "--wait-timeout", "120", "worker", "web")
        except BaseException:
            if json.loads(STATE.read_text())["phase"] != "committed":
                recover()
            raise
    print("Update installed. Active installation: " + str(destination))
    print("Original volumes and encrypted snapshot retained. No automatic deletion.")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recover", action="store_true")
    parser.add_argument(
        "--archive", help="Local archive or HTTPS URL; private token via LUMEN_DOWNLOAD_TOKEN"
    )
    parser.add_argument("--sha256", help="Trusted release digest, obtained separately from the download")
    parser.add_argument("--destination", help="New installation directory")
    parser.add_argument("--repository")
    parser.add_argument("--password-file")
    parser.add_argument("--restic", default="restic")
    parser.add_argument("--scratch-dir", help="Existing directory for the bounded recovery copy.")
    args = parser.parse_args()
    args.init = False
    STATE.parent.mkdir(mode=0o700, exist_ok=True)
    with STATE.with_suffix(".lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if args.recover:
                recover()
            elif all((args.archive, args.sha256, args.destination, args.repository, args.password_file)):
                update(args)
            else:
                parser.error(
                    "Supply archive, sha256, destination, repository and password-file, or --recover."
                )
        except Exception as error:
            # Network errors may contain secret URLs; never print their raw text.
            detail = (
                str(error)
                if type(error) in (ValueError, RuntimeError)
                else "Check download access, Docker and available disk space."
            )
            parser.exit(
                1,
                f"Update stopped ({type(error).__name__}): {detail} Original data retained. Inspect .runtime/update.json; run --recover after an interrupted switch.\n",
            )


if __name__ == "__main__":
    main()
