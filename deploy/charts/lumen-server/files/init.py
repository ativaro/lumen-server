"""Prepare a new chart volume using the server's existing initialization paths."""
import os
from pathlib import Path
import sys
import time


def main():
    os.umask(0o077)
    os.environ["LUMEN_DATA"] = "/state/data"
    os.environ["LUMEN_SERVICE_KEY_FILE"] = "/state/keys/key"
    if os.getenv("LUMEN_BOOTSTRAP_SECRET"):
        sys.path.insert(0, "/chart")
        from credentials import bootstrap

        bootstrap()

    import psycopg
    from server.db import migrate
    from server.code_runtime_auth import prepare

    Path("/state/data").mkdir(mode=0o700, exist_ok=True)
    Path("/state/keys").mkdir(mode=0o700, exist_ok=True)
    print("Waiting for PostgreSQL", flush=True)
    while True:
        try:
            with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], connect_timeout=3):
                break
        except psycopg.OperationalError:
            time.sleep(2)

    migrate()
    prepare()
    print("Database, app directories and private Code capability prepared", flush=True)


if __name__ == '__main__':
    main()
