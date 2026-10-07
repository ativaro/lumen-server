#!/usr/bin/env python3
"""Trust this local Docker installation's public CA in the current user's Chromium store."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    if not shutil.which("certutil"):
        raise SystemExit("certutil fehlt. Unter CachyOS/Arch: Paket nss; unter Debian: libnss3-tools.")
    root = Path(__file__).resolve().parents[1]
    cert = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "web", "cat", "/data/caddy/pki/authorities/local/root.crt"],
        cwd=root,
    )
    with tempfile.TemporaryDirectory(prefix="lumen-ca-") as temporary:
        path = Path(temporary) / "root.crt"
        path.write_bytes(cert)
        subprocess.run(["openssl", "x509", "-in", str(path), "-checkend", "0", "-noout"], check=True)
        der = subprocess.check_output(["openssl", "x509", "-in", str(path), "-outform", "DER"])
        nickname = "Lumen Server Local CA " + hashlib.sha256(der).hexdigest()[:12]
        legacy = Path.home() / ".pki/nssdb"
        database = legacy if legacy.exists() else Path.home() / ".local/share/pki/nssdb"
        database.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = "sql:" + str(database)
        if not (database / "cert9.db").exists():
            if (database / "cert8.db").exists():
                raise SystemExit("Alte NSS-Datenbank vorhanden. Zertifikat bitte im Browser importieren.")
            subprocess.run(["certutil", "-N", "--empty-password", "-d", target], check=True)
        subprocess.run(
            ["certutil", "-A", "-d", target, "-t", "C,,", "-n", nickname, "-i", str(path)], check=True
        )
        subprocess.run(["certutil", "-V", "-d", target, "-u", "L", "-n", nickname], check=True)
    print("Lokale Lumen-CA für HTTPS vertraut: " + nickname)
    print("Browserseite neu laden. Falls nötig den Browser später vollständig neu starten.")


if __name__ == "__main__":
    main()
