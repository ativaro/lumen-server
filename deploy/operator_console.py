#!/usr/bin/env python3
"""Private loopback UI for the Docker host operator, never part of the web service."""

import argparse
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import webbrowser

ROOT = Path(__file__).resolve().parents[1]


def command(body):
    """Only the existing, fixed recovery/update entry points can be executed."""
    action = body.get("action")
    if action == "recover":
        return [sys.executable, str(ROOT / "deploy/update.py"), "--recover"]
    if action not in ("backup", "restore", "update"):
        raise ValueError("Unknown operation")
    repository = body.get("repository", "").strip()
    if not repository or len(repository) > 2048 or any(c in repository for c in "\r\n\0"):
        raise ValueError("A valid recovery repository is required")
    if not isinstance(body.get("password"), str) or not 1 <= len(body["password"]) <= 4096:
        raise ValueError("Enter the recovery password")
    restic = str(ROOT / ".runtime/restic") if (ROOT / ".runtime/restic").is_file() else "restic"
    args = [
        sys.executable,
        str(ROOT / ("deploy/update.py" if action == "update" else "deploy/recovery.py")),
        "--repository",
        repository,
        "--restic",
        restic,
    ]
    if action != "update":
        args += [action]
    if action == "backup" and body.get("initialize") is True:
        args += ["--init"]
    if action in ("restore", "update"):
        destination = body.get("destination", "")
        if not destination or not Path(destination).is_absolute():
            raise ValueError("Choose an absolute, empty installation directory")
        target = Path(destination).resolve()
        if target == ROOT or ROOT in target.parents or target in ROOT.parents:
            raise ValueError("Choose a separate installation directory")
        args += ["--destination", str(target)]
    if action in ("backup", "update") and body.get("scratch_dir"):
        scratch = body["scratch_dir"]
        if not isinstance(scratch, str) or not Path(scratch).is_absolute() or any(c in scratch for c in "\r\n\0"):
            raise ValueError("Choose an existing absolute scratch directory")
        args += ["--scratch-dir", scratch]
    if action == "restore":
        import re

        project = body.get("project", "")
        snapshot = body.get("snapshot", "latest")
        if not re.fullmatch("[a-z][a-z0-9-]{2,50}", project) or not re.fullmatch(
            "latest|[0-9a-f]{8,64}", snapshot
        ):
            raise ValueError("Check project name and snapshot")
        args += ["--project", project, "--snapshot", snapshot]
    if action == "update":
        import re
        from urllib.parse import urlsplit

        archive, checksum = body.get("archive", ""), body.get("sha256", "")
        if not archive or not re.fullmatch("[0-9a-f]{64}", checksum):
            raise ValueError("Provide the release archive and trusted SHA-256")
        if not Path(archive).is_absolute() and urlsplit(archive).scheme != "https":
            raise ValueError("Use an absolute archive path or HTTPS URL")
        args += ["--archive", archive, "--sha256", checksum]
    return args


class Console(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = "http://127.0.0.1:" + str(self.server_port)
        self.token = secrets.token_urlsafe(32)
        self.guard = threading.Lock()
        self.job = dict(state="idle", message="Bereit", action="")

    def execute(self, body, args):
        try:
            # Password stays on the host in a private temporary file; not argv or logs.
            with tempfile.TemporaryDirectory(prefix="lumen-operator-") as tmp:
                if body["action"] != "recover":
                    key = Path(tmp) / "key"
                    key.write_text(body.pop("password"))
                    key.chmod(0o600)
                    # Global argparse flags precede the backup/restore subcommand.
                    args[2:2] = ["--password-file", str(key)]
                env = dict(os.environ)
                token = body.pop("download_token", "")
                if token:
                    env["LUMEN_DOWNLOAD_TOKEN"] = token
                result = subprocess.run(
                    args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            message = (
                "Abgeschlossen. Ziel und Sicherung bleiben erhalten."
                if result.returncode == 0
                else "Nicht abgeschlossen. Prüfe Zugriff, freien Speicher und laufende Aufträge. Details im Betriebsleitfaden."
            )
            self.job = dict(
                state="done" if result.returncode == 0 else "error",
                message=message,
                action=body["action"],
                destination=body.get("destination", ""),
            )
        except Exception:
            self.job = dict(
                state="error", message="Host-Werkzeug konnte nicht ausgeführt werden.", action=body["action"]
            )
        finally:
            body.clear()
            self.guard.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Never log bearer headers or submitted credentials.

    def send(self, code, data, content="application/json"):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        self.wfile.write(raw)

    def authenticated(self):
        return self.headers.get("Host") == self.server.origin.removeprefix("http://") and hmac.compare_digest(
            self.headers.get("Authorization", ""), "Bearer " + self.server.token
        )

    def do_GET(self):
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            return self.send(403, {})
        if self.path == "/status" and self.authenticated():
            return self.send(200, self.server.job)
        public = {
            "/operator.en.json": ("operator.en.json", "application/json"),
            "/": ("operator.html", "text/html; charset=utf-8"),
            "/operator.js": ("operator.js", "text/javascript"),
            "/operator.css": ("operator.css", "text/css"),
        }
        if self.path in public:
            name, mime = public[self.path]
            return self.send(200, (ROOT / "deploy" / name).read_bytes(), mime)
        self.send(403, {})

    def do_POST(self):
        if (
            self.path not in ("/run", "/release")
            or not self.authenticated()
            or self.headers.get("Origin") != self.server.origin
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.send(403, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16384:
                return self.send(413, {})
            self.connection.settimeout(5)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError("Invalid operation")
            if self.path == "/release":
                from releases import inspect_channel

                try:
                    release = inspect_channel(body["url"], body["public_key"], body.get("download_token", ""))
                except Exception:
                    return self.send(
                        400,
                        dict(
                            message="Release nicht verifiziert. Prüfe Adresse, Zugang und den separat bezogenen öffentlichen Schlüssel."
                        ),
                    )
                return self.send(200, release)
            args = command(body)
        except (ValueError, TypeError, AttributeError):
            return self.send(400, dict(message="Bitte die markierten Angaben vollständig prüfen."))
        if not self.server.guard.acquire(blocking=False):
            return self.send(409, dict(message="Ein Vorgang läuft bereits."))
        self.server.job = dict(
            state="running",
            action=body["action"],
            message="Vorgang läuft. Dieses Fenster kann geöffnet bleiben.",
        )
        threading.Thread(target=self.server.execute, args=(body, args), daemon=False).start()
        self.send(202, self.server.job)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18749)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--install-shortcut", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.install_shortcut:
        target = (
            Path(os.getenv("XDG_DATA_HOME", str(Path.home() / ".local/share")))
            / "applications/lumen-server-operator.desktop"
        )
        target.parent.mkdir(parents=True, exist_ok=True)

        def quoted(value):
            return (
                '"'
                + str(value).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
                + '"'
            )

        target.write_text(
            "[Desktop Entry]\nType=Application\nName=Lumen Server · Betrieb\nName[en]=Lumen Server · Operations\nComment=Sicherung, Wiederherstellung und Updates\nIcon=network-server\nTerminal=false\nCategories=System;\nExec="
            + quoted(sys.executable)
            + " "
            + quoted(Path(__file__).resolve())
            + "\n"
        )
        return
    (ROOT / ".runtime").mkdir(exist_ok=True, mode=0o700)
    with (ROOT / ".runtime/operator.lock").open("w") as lock:
        location = ROOT / ".runtime/operator.url"
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if location.exists() and not args.no_browser:
                webbrowser.open(location.read_text().strip())
                return
            raise SystemExit("Der Host-Assistent läuft bereits.")
        server = Console(args.port)
        url = server.origin + "/#" + server.token
        location.write_text(url)
        location.chmod(0o600)
        # Fragment is not sent in HTTP requests. This URL grants host operator access.
        if args.no_browser:
            print(url, flush=True)
        else:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            location.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
