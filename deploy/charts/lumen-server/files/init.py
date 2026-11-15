"""Prepare a new chart volume: credentials, private folders and the database wait.

The native owner migrates the schema (init container `migrate`, then again at API start)
and writes the private Code capability itself; nothing here imports server code.
"""
import os
from pathlib import Path
import socket
import sys
import time
from urllib.parse import urlsplit


def main():
    os.umask(0o077)
    if os.getenv("LUMEN_BOOTSTRAP_SECRET"):
        sys.path.insert(0, "/chart")
        from credentials import bootstrap

        bootstrap()
    Path("/state/data").mkdir(mode=0o700, exist_ok=True)
    Path("/state/keys").mkdir(mode=0o700, exist_ok=True)
    # Decrypted working copies stay in memory, on their own device, readable only by the app.
    scratch = Path("/compose-scratch/private")
    scratch.mkdir(mode=0o700, exist_ok=True)
    if scratch.is_symlink() or scratch.stat().st_mode & 0o077:
        raise SystemExit("Ungültiger Arbeitsbereich.")
    database = urlsplit(os.environ["LUMEN_DATABASE_URL"])
    print("Waiting for PostgreSQL", flush=True)
    while True:
        try:
            with socket.create_connection((database.hostname, database.port or 5432), timeout=3):
                break
        except OSError:
            time.sleep(2)
    print("App directories prepared; the database accepts connections", flush=True)


if __name__ == "__main__":
    main()
