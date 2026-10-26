#!/usr/bin/env python3
import argparse
import os
import secrets
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

p = argparse.ArgumentParser(description="Lumen Server sicher auf einem eigenen Docker-Host starten.")
p.add_argument("--origin", default="https://localhost:18443")
p.add_argument("--bind", default="127.0.0.1")
p.add_argument(
    "--email",
    help="ACME-E-Mail für ein öffentlich gültiges TLS-Zertifikat. Ohne diese Option: lokale Zertifizierungsstelle.",
)
p.add_argument("--prepare-only", action="store_true")
a = p.parse_args()
root = Path(__file__).resolve().parents[1]
os.chdir(root)
u = urlsplit(a.origin)
if (
    u.scheme != "https"
    or not u.hostname
    or u.username
    or u.password
    or u.path
    or u.query
    or u.fragment
    or any(c.isspace() for c in a.origin)
):
    p.error("--origin muss eine reine HTTPS-Adresse sein.")
if any(c.isspace() for c in a.bind) or (
    a.email and (any(c.isspace() for c in a.email) or "@" not in a.email)
):
    p.error("Ungültige Bind-Adresse oder E-Mail.")
env = root / ".env"
if not env.exists():
    values = {
        "LUMEN_DB_PASSWORD": secrets.token_hex(32),
        "LUMEN_SECRET_KEY": secrets.token_hex(32),
        "LUMEN_SETUP_TOKEN": secrets.token_urlsafe(32),
        "LUMEN_ORIGIN": a.origin,
        "LUMEN_PORT": u.port or 443,
        "LUMEN_BIND": a.bind,
        "LUMEN_TLS": a.email or "internal",
    }
    fd = os.open(env, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in values.items()))
    print("Einrichtungsschlüssel wurde in .env gespeichert (LUMEN_SETUP_TOKEN).")
else:
    print("Vorhandene .env wird beibehalten.")
if not a.prepare_only:
    os.environ['LUMEN_DOCKER_GID'] = str(Path('/var/run/docker.sock').stat().st_gid)
    subprocess.run(["docker", "compose", "up", "-d", "--build"], check=True)
print("Webadresse: " + a.origin)
