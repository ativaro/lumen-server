"""Private one-time preparation for the image-based container distribution."""

import argparse
import ctypes
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import time
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

FOLDERS = {"app": 10001, "app/code-projects": 10001, "app/code-runtime": 10001,
           "keys": 10001, "db": 999, "backups": 0, "caddy-data": 0, "caddy-config": 0}


def own(path, uid, gid):
    os.chown(path, uid, gid, follow_symlinks=False)


def private_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 16384:
        raise ValueError("Installationsdatei muss privat und regulär sein.")
    with path.open() as stream:
        return json.load(stream)


def configuration(state):
    if state.is_symlink() or not state.is_dir():
        raise ValueError("Installationsordner muss ein echtes Verzeichnis sein.")
    value = private_file(state / ".lumen-install.json")
    if (
        not isinstance(value, dict)
        or value.get("format") != 1
        or set(value)
        != {
            "format",
            "origin",
            "bind",
            "name",
            "uid",
            "gid",
            "host_dir",
            "email",
            "network",
            "secrets",
        }
    ):
        raise ValueError("Unbekannter Installationsstand.")
    if any(
        not isinstance(value[k], str) for k in ("origin", "bind", "name", "host_dir", "email", "network")
    ) or any(type(value[k]) is not int for k in ("uid", "gid")):
        raise ValueError("Ungültiger Installationsstand.")
    if (
        not isinstance(value["secrets"], dict)
        or set(value["secrets"]) != {"LUMEN_DB_PASSWORD", "LUMEN_SECRET_KEY", "LUMEN_SETUP_TOKEN"}
        or any(
            not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in value["secrets"].values()
        )
    ):
        raise ValueError("Ungültiger Installationsstand.")
    return value


def read(state):
    return {k: v for k, v in configuration(Path(state)).items() if k != "secrets"}


def setup_link(state):
    value = configuration(Path(state))
    return value["origin"] + "/#setup=" + value["secrets"]["LUMEN_SETUP_TOKEN"]


def check(state, host_dir):
    saved = read(state)
    if not host_dir or saved["host_dir"] != host_dir:
        raise ValueError("Datenordner wurde verschoben. Eine geprüfte Wiederherstellung verwenden.")
    saved.pop("format")
    saved.pop("network")
    return prepare(Path(state), **saved)


def preflight():
    from .memory_install import supported

    if not supported():
        raise ValueError("Dieses Paket benötigt Linux x86_64 mit AVX2.")
    if ctypes.CDLL(None, use_errno=True).syscall(444, 0, 0, 1) < 6:
        raise ValueError("Die KI-Sandbox benötigt Landlock ABI 6 oder neuer.")


def probe(origin):
    certificate = Path('/data/caddy/pki/authorities/local/root.crt')
    context = ssl.create_default_context(cafile=str(certificate) if certificate.is_file() else None)
    client = build_opener(ProxyHandler({}), HTTPSHandler(context=context))
    for attempt in range(15):
        try:
            with client.open(Request(origin + '/', headers={'User-Agent': 'Lumen-Installer'}), timeout=5) as response:
                if response.status == 200 and b'<div id="root">' in response.read(65536):
                    return
        except OSError:
            pass
        if attempt < 14:
            time.sleep(1)
    raise ValueError('Weboberfläche ist noch nicht erreichbar; Webadresse, Zertifikat und Containerlogs prüfen.')


def proxy_network():
    occupied = []
    for line in os.environ.get("LUMEN_USED_NETWORKS", "").splitlines():
        if line.strip():
            occupied.append(ipaddress.ip_network(line.strip(), strict=False))
    for line in os.environ.get("LUMEN_HOST_ROUTES", "").splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8 or fields[7] == "00000000":
            continue
        address = str(ipaddress.IPv4Address(int(fields[1], 16).to_bytes(4, "little")))
        mask = str(ipaddress.IPv4Address(int(fields[7], 16).to_bytes(4, "little")))
        occupied.append(ipaddress.ip_network(address + "/" + mask, strict=False))
    for _ in range(256):
        candidate = ipaddress.ip_network(
            "172." + str(16 + secrets.randbelow(16)) + "." + str(secrets.randbelow(256)) + ".0/27"
        )
        if not any(candidate.version == n.version and candidate.overlaps(n) for n in occupied):
            return str(candidate)
    raise ValueError("Kein freies internes Netz gefunden.")


def prepare(state, *, origin, bind, name, uid, gid, host_dir=None, email=""):
    if email and not re.fullmatch(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", email):
        raise ValueError("Ungültige Zertifikatsadresse.")
    state = Path(state)
    u = urlsplit(origin)
    if (
        u.scheme not in ("http", "https")
        or not u.hostname
        or not re.fullmatch(r"[a-zA-Z0-9.-]+", u.hostname)
        or u.username
        or u.password
        or u.path not in ("", "/")
        or u.query
        or u.fragment
        or any(c.isspace() for c in origin)
    ):
        raise ValueError("Eine reine HTTP(S)-Adresse verwenden.")
    port = u.port or (443 if u.scheme == 'https' else 80)
    if not 1 <= port <= 65535:
        raise ValueError("Ungültiger Port.")
    if (
        not isinstance(uid, int)
        or not isinstance(gid, int)
        or min(uid, gid) < 0
        or max(uid, gid) > 2147483647
    ):
        raise ValueError("Ungültiger Besitzer.")
    address = ipaddress.ip_address(bind)
    if address.version != 4:
        raise ValueError("Eine IPv4-Bind-Adresse verwenden.")
    if u.scheme == 'http' and (u.hostname not in ('localhost', '127.0.0.1') or not address.is_loopback):
        raise ValueError("HTTP ist ausschließlich für localhost mit lokaler Bind-Adresse erlaubt.")
    if u.scheme == 'http' and email:
        raise ValueError("Eine Zertifikatsadresse benötigt HTTPS.")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,62}", name):
        raise ValueError("Ungültiger Installationsname.")
    root = str(host_dir or state.absolute())
    if not Path(root).is_absolute() or any(c in root for c in '\n\r\0$,`\\"'):
        raise ValueError("Einen absoluten lokalen Datenordner verwenden.")
    if state.is_symlink() or not state.is_dir():
        raise ValueError("Datenordner muss ein echtes Verzeichnis sein.")
    expected = dict(
        format=1,
        origin=origin.rstrip("/"),
        bind=str(address),
        name=name,
        uid=uid,
        gid=gid,
        host_dir=root,
        email=email,
    )
    marker = state / ".lumen-install.json"
    if marker.exists() or marker.is_symlink():
        value = configuration(state)
        if {k: v for k, v in value.items() if k not in ("secrets", "network")} != expected:
            raise ValueError(
                "Installation bereits vorbereitet. Bestehende Adresse und Datenablage verwenden."
            )
    else:
        if any(state.iterdir()):
            raise ValueError("Einen leeren Datenordner für die neue Installation wählen.")
        value = {
            **expected,
            "network": proxy_network(),
            "secrets": {
                k: secrets.token_hex(32)
                for k in ("LUMEN_DB_PASSWORD", "LUMEN_SECRET_KEY", "LUMEN_SETUP_TOKEN")
            },
        }
        state.chmod(0o700)
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        own(marker, uid, gid)
    state.chmod(0o700)
    # Committed private metadata precedes derived files so interrupted preparation can resume.
    env = {
        **value["secrets"],
        "LUMEN_ORIGIN": value["origin"],
        "LUMEN_PORT": str(port),
        "LUMEN_BIND": value["bind"],
        "LUMEN_TLS": email or "internal",
        "LUMEN_INSTALL_ROOT": root,
        "COMPOSE_PROJECT_NAME": name,
        "LUMEN_GUIDED_SETUP": "1",
    }
    if u.scheme == 'http':
        env['LUMEN_COOKIE_SECURE'] = 'false'
    block = ipaddress.ip_network(value["network"])
    if block.version != 4 or block.prefixlen != 27:
        raise ValueError("Unbekannte Installationsnetze. Bestehenden geprüften Launcher verwenden.")
    network, private, outside, _ = block.subnets(new_prefix=29)
    env.update(
        LUMEN_PROXY_SUBNET=str(network),
        LUMEN_PRIVATE_SUBNET=str(private),
        LUMEN_OUTSIDE_SUBNET=str(outside),
        LUMEN_PROXY_WEB=str(network.network_address + 2),
        LUMEN_PROXY_API=str(network.network_address + 3),
    )
    content = "".join(k + "=" + json.dumps(v, ensure_ascii=False) + "\n" for k, v in env.items())
    path = state / ".env"
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or path.read_text() != content:
            raise ValueError("Bestehende Konfiguration wurde geändert; keine Schlüssel überschrieben.")
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        own(path, uid, gid)
    for name, owner in FOLDERS.items():
        path = state / name
        if not path.exists() and not path.is_symlink():
            path.mkdir(mode=0o700)
        if path.is_symlink() or not path.is_dir():
            raise ValueError("Ungültiges Datenverzeichnis.")
        own(path, owner, owner)
    control = state / "updater-api"
    if not control.exists():
        control.mkdir(mode=0o755)
    if control.is_symlink() or not control.is_dir():
        raise ValueError("Ungültiges Updater-Verzeichnis.")
    own(control, 0, 10001)
    control.chmod(0o755)
    own(state, uid, gid)
    return read(state)


def main():
    p = argparse.ArgumentParser(description="Lumen Server · Containerinstallation")
    p.add_argument("action", choices=["prepare", "check", "info", "link", "preflight", "probe"])
    p.add_argument("--directory", default="/install")
    p.add_argument("--field", choices=["name", "origin"])
    p.add_argument("--host-dir")
    p.add_argument("--email", default="")
    p.add_argument("--origin", default="https://localhost:18443")
    p.add_argument("--bind", default="127.0.0.1")
    p.add_argument("--name", default="lumen-server")
    p.add_argument("--uid", type=int, default=1000)
    p.add_argument("--gid", type=int, default=1000)
    a = p.parse_args()
    try:
        if a.action == "preflight":
            preflight()
        elif a.action == 'probe':
            probe(a.origin)
        elif a.action == "prepare":
            print(
                json.dumps(
                    prepare(
                        Path(a.directory),
                        origin=a.origin,
                        bind=a.bind,
                        name=a.name,
                        uid=a.uid,
                        gid=a.gid,
                        host_dir=a.host_dir,
                        email=a.email,
                    )
                )
            )
        elif a.action == "check":
            check(a.directory, a.host_dir)
        elif a.action == "link":
            print(setup_link(a.directory))
        else:
            value = read(a.directory)
            print(value[a.field] if a.field else json.dumps(value))
    except (ValueError, OSError, json.JSONDecodeError) as error:
        p.exit(
            1,
            "Lumen: Vorbereitung oder private Konfiguration prüfen. "
            + (str(error) if isinstance(error, ValueError) else "")
            + "\n",
        )


if __name__ == "__main__":
    main()
