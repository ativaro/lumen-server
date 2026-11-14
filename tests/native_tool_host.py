"""Own one native tool listener and dispatch its private domain callbacks."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import selectors
import subprocess
from threading import Thread

LIMIT = 8 * 1024 * 1024


@contextmanager
def start(config, dispatch):
    binary = Path(os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("Der native Engine-Pfad muss absolut sein.")
    env = {key: os.environ[key] for key in ("SSL_CERT_FILE", "SSL_CERT_DIR") if key in os.environ}
    process = subprocess.Popen([str(binary), "tool-host"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    failures = []
    thread = None

    def write(value):
        raw = json.dumps(value, ensure_ascii=False).encode() + b"\n"
        if len(raw) > LIMIT:
            raise RuntimeError("Werkzeugantwort zu groß.")
        process.stdin.write(raw)
        process.stdin.flush()

    def check():
        if failures or process.poll() is not None:
            raise RuntimeError("Die native Werkzeugverbindung ist beendet.")

    def receive():
        try:
            while line := process.stdout.readline(LIMIT + 1):
                if len(line) > LIMIT or not line.endswith(b"\n"):
                    raise RuntimeError("Ungültige Werkzeuganfrage.")
                request = json.loads(line)["request"]
                if (type(request.get("id")) is not int or request["id"] < 1
                        or request.get("operation") not in {"check", "list", "call", "stdio"}):
                    raise RuntimeError("Ungültige Werkzeuganfrage.")
                write({"id": request["id"], "value": dispatch(request["operation"], request["data"])})
        except Exception:
            failures.append(True)
            if process.poll() is None:
                process.terminate()

    try:
        write(dict(config, parent=os.getpid()))
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            if not ready.select(5):
                raise RuntimeError("Die native Werkzeugverbindung startet nicht.")
        line = process.stdout.readline(4097)
        if len(line) > 4096:
            raise RuntimeError("Ungültige Werkzeugbereitschaft.")
        port = json.loads(line)["ready"]["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise RuntimeError("Ungültige Werkzeugbereitschaft.")
        thread = Thread(target=receive, daemon=True)
        thread.start()
        yield port, check
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        if thread:
            thread.join(timeout=1)
        process.stdin.close()
        process.stdout.close()
