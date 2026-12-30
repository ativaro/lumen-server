#!/usr/bin/env python3
"""Lumen's outbound-only desktop connector. Its HTTPS requests to the Lumen Server go through the Lumen
service (native/service, `bridge.*`); restic is needed only for backups."""

from contextlib import closing
import argparse
import base64
import errno
import fcntl
import getpass
import hashlib
import http.client
import io
import json
import math
import os
import platform
import re
import secrets
import shutil
import sqlite3
import socket
import signal
from ipaddress import IPv4Address, IPv4Interface
import ssl
import subprocess
import sys
import time
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, urlencode
from uuid import UUID

import lumen_service

ROOT = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lumen-server"
CONFIG = ROOT / "connection.json"
# The pairing the service itself uses; a connector profile of its own (`--config-dir`) is another one.
DEFAULT_CONFIG = CONFIG


def t(de, en):
    """The sentence in the person's language. The Server ships this module to Desktops of other versions, so both
    sentences travel with it; loaded without a Desktop, as by the Server's own tests, the German one stands."""
    try:
        from lumen_i18n import language
    except ImportError:
        return de
    return de if language() == "de" else en


def seat_path():
    """The person's own key of the desktop conversation: a file of its own beside the pairing, never part of
    `connection.json`, from which the engine's configuration and `mcp-config` are made. Only the service reads
    it (`native/service/src/seat.rs`)."""
    return CONFIG.parent / "seat.json"


def take_seat(config):
    """The key out of the server's pairing answer, so that `config` is what `connection.json` holds."""
    key = config.pop("seat_token", None)
    return key if isinstance(key, str) else None


def save_seat(config, key):
    """Keeps the key of this pairing in `seat.json` (0600), or removes an earlier pairing's key when the server
    issued none (an older server, or a pairing that did not ask)."""
    if key:
        save_private(seat_path(), json.dumps(dict(server=config["server"], device_id=config["device_id"], seat_token=key)))
    else:
        forget_seat()


def forget_seat():
    seat_path().unlink(missing_ok=True)


def announce_chat(count):
    """The number of unread chat messages, on the icon of Lumen Chat & Meet in the task manager (the service sends it
    to the session). No service, no session bus: no number, and the connector goes on."""
    try:
        lumen_service.ask({"op": "launcher.count", "app": "lumen-chat", "count": count}, timeout=2)
    except (OSError, ValueError, OverflowError):
        pass


def forget_kept():
    """What Chat & Meet kept for this pairing (the words of its drafts and its unsent messages, in a folder beside the
    pairing that the service writes) goes with it, and so does the number on its icon. Another profile's pairing
    (`--config-dir`) has none of its own."""
    if CONFIG != DEFAULT_CONFIG:
        return
    announce_chat(0)
    try:
        if lumen_service.ask(dict(op="kept.forget")).get("ok") is True:
            return
    except (OSError, ValueError):
        pass
    # The pairing has ended all the same.
    print(t("Gespeicherte Chat-Entwürfe ließen sich nicht entfernen.", "Saved chat drafts could not be removed."),
          file=sys.stderr)


def has_seat(config):
    """Whether this desktop holds a usable key for the server of `config`. The service answers yes or no from its
    own folder and keeps the key; an older service answers `unknown_op`, which is no."""
    answer = lumen_service.ask(dict(op="bridge.seat", server=config["server"]))
    return answer.get("seat") is True


def save_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


class Unreadable(ValueError):
    """There is a pairing file and it cannot be used."""


def read_config(path=None):
    """The pairing in CONFIG, read by the service alone (`pairing.read`: the user's own file, 0600, no link,
    at most 64 KiB, a plain HTTPS address, device ID and token). FileNotFoundError without one, Unreadable
    when it cannot be used."""
    path = CONFIG if path is None else path
    answer = lumen_service.ask(dict(op="pairing.read", path=str(path.absolute())))
    if "failed" in answer:
        raise Unreadable(t("Die Serververbindung ist nicht lesbar. Bitte neu verbinden.",
                           "The server connection cannot be read. Please connect again."))
    if answer["pairing"] is None:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
    return json.loads(answer["pairing"])


def stop_computer():
    """Turns "Lumen may use this computer" off, which also ends its running commands, and with it "Lumen may use this
    computer's AI model". The switches themselves live in the service (native/service/src/computer.rs, model.rs)."""
    try:
        subprocess.run([lumen_service.program(), "computer", "off"], check=True, capture_output=True, timeout=30)
    except (OSError, ValueError, subprocess.SubprocessError):
        print(t("„Befehle auf diesem Rechner“ ließ sich nicht ausschalten.",
                "“Commands on this computer” could not be turned off."), file=sys.stderr)


def save_disconnected(config):
    archive = ROOT / ("disconnected-" + str(UUID(config["device_id"])) + ".json")
    if archive.exists() and config.get("sync_binding"):
        try:
            from drive_sync import disconnected_config
            config = disconnected_config(config)
        except (ImportError, OSError, ValueError, KeyError, TypeError):
            # A standalone connector or unreadable Drive state must still be able to detach.
            pass
    save_private(archive, json.dumps(config))


def disconnect(config, local=False):
    """Keep the old backup coordinates; detach locally only after the server confirms. `local`: the person's own
    choice in the window where it cannot confirm (silent, installed anew, another certificate authority); the
    same here, without its answer."""
    with (ROOT / "pairing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if CONFIG.exists() and read_config() != config:
            raise ValueError(t("Die Serververbindung wurde geändert. Bitte erneut öffnen.",
                               "The server connection changed. Please open again."))
        result = None
        if not local:
            result = request(config, "/bridge/disconnect", {})
            if result.get("ok") is not True or result.get("device_id") != config["device_id"]:
                raise ValueError(t("Der Server hat die Trennung nicht bestätigt.",
                                   "The server did not confirm the disconnection."))
        save_disconnected(config)
        if CONFIG.exists():
            if read_config() != config:
                raise ValueError(t("Die Serververbindung wurde geändert. Bitte erneut öffnen.",
                                   "The server connection changed. Please open again."))
            if CONFIG == DEFAULT_CONFIG:
                stop_computer()
            CONFIG.unlink()
            forget_seat()
            # After the pairing: a window still open then keeps nothing more, so nothing comes back.
            forget_kept()
    return result


def set_unreadable_aside():
    """The person's own click in the window: a pairing nobody can read goes out of the way, under a name that
    keeps what it holds, and what belonged to it ends with it. A new link from the server then connects again."""
    with (ROOT / "pairing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            read_config()
        except Unreadable:
            if CONFIG == DEFAULT_CONFIG:
                stop_computer()
            CONFIG.replace(CONFIG.with_name("unreadable-connection.json"))
            forget_seat()
            forget_kept()
        else:
            raise ValueError(t("Die Serververbindung wurde geändert. Bitte erneut öffnen.",
                               "The server connection changed. Please open again."))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _connection(config):
    """What every request through the service names: the server, the token, the CA and the language of this window,
    which the service sends as `Accept-Language`, so that the Server can answer the words it writes in it."""
    from lumen_i18n import language
    return dict(server=config["server"], token=config.get("token") or "", ca_file=config.get("ca_file") or "",
                language=language())


class Incomplete(ConnectionResetError, http.client.IncompleteRead):
    """An answer that broke off: urllib's IncompleteRead and, like its RemoteDisconnected, an OSError too, so
    that no thread or loop which waits out a broken network ends by it."""

    def __init__(self):
        http.client.IncompleteRead.__init__(self, b"")


def _failure(answer, url):
    """The exception urllib raised for the same outcome of a `bridge.*` request."""
    if "status" in answer:
        headers = http.client.HTTPMessage()
        for name, value in answer["headers"]:
            headers[name] = value
        body = io.BytesIO(base64.b64decode(answer["body"]))
        return urllib.error.HTTPError(url, answer["status"], answer["reason"], headers, body)
    kind, reason, errno = answer.get("failure"), answer.get("reason", ""), answer.get("errno")
    cause = OSError(errno, os.strerror(errno)) if errno else OSError(reason)
    if kind == "connect":
        return urllib.error.URLError(cause)
    if kind == "certificate":
        return urllib.error.URLError(ssl.SSLCertVerificationError(1, reason))
    if kind == "tls":
        return urllib.error.URLError(ssl.SSLError(1, reason))
    if kind == "timeout":
        return TimeoutError("timed out")
    if kind == "closed":
        return http.client.RemoteDisconnected(reason)
    if kind == "incomplete":
        return Incomplete()
    return cause if kind in ("ca", "file") else ValueError(reason)


class TooLarge(ValueError):
    """The Server's answer is more than the service reads. The Server is there, and what was sent has arrived."""
    too_large = 'too_large'


def server_reason(error):
    """The Server's own sentence for a refusal (`detail`), or '' where something else answered, as a proxy does."""
    try:
        detail = json.loads(error.read(65536)).get("detail")
    except (AttributeError, KeyError, ValueError, OSError):
        return ""
    return detail if isinstance(detail, str) else ""


def tls_context(config):
    """For the Qt side's own TLS connections (Drive, apps): what the service's client trusts, the CA file
    alone, or the system's CAs and the Lumen Server CAs the user trusted in the NSS store."""
    answer = lumen_service.ask(dict(op="bridge.trust", ca_file=config.get("ca_file") or ""), timeout=15)
    if "pem" not in answer:
        raise _failure(answer, config.get("server", ""))
    if answer["only"]:
        return ssl.create_default_context(cadata=answer["pem"])
    context = ssl.create_default_context()
    if answer["pem"]:
        context.load_verify_locations(cadata=answer["pem"])
    return context


def _ask(config, path, body, timeout, seat=False):
    """`seat`: the request is for the person's own key (the ticket of an app session, a task, a decision). It carries
    only that and the proof of the running service; the service takes pairing and key from its own folder
    (`native/service/src/seat.rs`) and, where it has none to lend, sends the request as any other, with the device
    token. The proof is new at every start of the service, and `ask` starts or replaces the service: read before that,
    it is the old one's or none, and a service that holds a key answers `seat: "stale"` and sends nothing. Then the
    proof is read again, the service running, and the request goes once more; refused again, it goes as an ordinary
    request. Nothing was sent before, so nothing is sent twice."""
    def send(seated):
        return lumen_service.ask(
            dict(op="bridge.request", **_connection(config), path=path,
                 body=None if body is None else json.dumps(body), timeout=timeout,
                 **(dict(seat=True, proof=lumen_service.seat_proof()) if seated else {})),
            # Every step within `timeout`, the whole within four times it (native/service/README.md).
            timeout=4 * timeout + 5,
        )
    answer = send(seat)
    if seat and answer.get("seat") == "stale":
        answer = send(True)
        if answer.get("seat") == "stale":
            answer = send(False)
    if answer.get("failure") == "too_large":
        raise TooLarge(t("Serverantwort ist zu groß.", "The server’s answer is too large."))
    if not 200 <= answer.get("status", 0) < 300:
        raise _failure(answer, config["server"] + path)
    return answer


class Answer(dict):
    """The JSON answer of a request made with the seat key, and what the service did with it: `seat` is "used",
    "missing" or "rejected" (see `request_seated`)."""
    seat = None


def request(config, path, body=None, *, timeout=15, seat=False):
    """`body` as JSON to the server (POST, or GET without one) through the service's client, and the JSON
    answer. Raises what urllib raised: HTTPError for a status outside 2xx (a redirect too), URLError when no
    connection comes about, TimeoutError, and TooLarge for an answer above the service's limit. `seat`: the service sends
    its seat key as the bearer when it holds one, so that the server counts what follows as the person's own; it
    takes this only for the ticket of an app session, a task and a decision, and for any other path refuses. The
    key never comes back; the answer says only what the service did (`Answer.seat`)."""
    answer = _ask(config, path, body, timeout, seat)
    value = json.loads(base64.b64decode(answer["body"]))
    if seat and isinstance(value, dict):
        value = Answer(value)
        state = answer.get("seat")
        # An older service knows no key and says nothing: that is "missing".
        value.seat = state if state in ("used", "rejected") else "missing"
    return value


def request_seated(config, path, body, *, timeout=15):
    """`request` for the person's own task, decision or ticket, with the answer's second part: whether the service
    sent it with her key ("used"), without one because the desktop holds none ("missing"), or with the device
    token because the Server refused the key with a 401 ("rejected"). Nothing but these three requests goes
    with the key, and neither do the command line `task`, MCP and the synchronization."""
    value = request(config, path, body, timeout=timeout, seat=True)
    return value, getattr(value, "seat", None) or "missing"


def request_task(config, body, *, timeout=15):
    """The person's own task in the desktop conversation (`POST /bridge/tasks`), as `request_seated`."""
    return request_seated(config, "/bridge/tasks", body, timeout=timeout)


def _receive(config, path, file, limit, check, timeout=20):
    """Streams `path` into the new file `file` through the service (`bridge.receive`); returns its size and
    SHA-256 once it is complete and synced. An exception of `check` (run at least every 0.1 s) closes the
    connection, and the service removes the partial file."""
    request = dict(op="bridge.receive", **_connection(config), path=path, file=file, limit=limit, timeout=timeout)
    with closing(lumen_service.stream(request, timeout + 5, check)) as lines:
        for answer in lines:
            if "received" in answer:
                continue
            if answer.get("failure") == "too_large":
                raise ValueError(t("Die Datei wurde verändert.", "The file was changed."))
            if not 200 <= answer.get("status", 0) < 300:
                raise _failure(answer, config["server"] + path)
            return answer


class Unverified(ValueError):
    """The Server's certificate cannot be verified, neither as the system does it nor with the one a link brings."""


def parse_pairing_uri(uri):
    """The server's address and the request's ID and key. `ca`, where the Server issued its certificate itself: the
    public root of that authority (Base64 DER), returned as `certificate` (PEM) beside the address."""
    if len(uri) > 8192:  # A certificate travels in the link; a larger one than Lumen's own authority too.
        raise ValueError(t("Ungültige Verbindungsanfrage.", "Invalid connection request."))
    link = urlsplit(uri)
    params = parse_qs(link.query, strict_parsing=True)
    if (
        link.scheme != "lumen-server"
        or link.netloc != "pair"
        or link.path
        or link.fragment
        or set(params) - {"ca"} != {"server", "id", "code"}
        or any(len(v) != 1 for v in params.values())
    ):
        raise ValueError(t("Ungültige Verbindungsanfrage.", "Invalid connection request."))
    server = params["server"][0]
    origin = urlsplit(server)
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.username
        or origin.password
        or origin.path
        or origin.query
        or origin.fragment
        or any(c.isspace() for c in server)
    ):
        raise ValueError(t("Die Serveradresse muss eine reine HTTPS-Adresse sein.",
                           "The server address must be a plain HTTPS address."))
    origin.port  # Validate the port before opening any network connection.
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", params["code"][0]):
        raise ValueError(t("Ungültiger Anfrageschlüssel.", "Invalid request key."))
    config = {"server": server}
    if "ca" in params:
        config["certificate"] = ssl.DER_cert_to_PEM_cert(base64.b64decode(params["ca"][0], validate=True))
    return config, {"id": str(UUID(params["id"][0])), "code": params["code"][0]}


def pairing_request(uri, action, capabilities=None):
    if action not in ("preview", "approve", "decline"):
        raise ValueError(t("Ungültige Aktion.", "Invalid action."))
    config, body = parse_pairing_uri(uri)
    certificate = config.pop("certificate", None)
    if action == "approve" and capabilities is not None:
        body["capabilities"] = capabilities
    if action == "approve":
        # The person's own key of the conversation here; an older server ignores the request and issues none.
        body["seat"] = True
    path = "/bridge/pairings/" + action

    def send():
        try:
            return request(config, path, body)
        except urllib.error.URLError as error:
            if not isinstance(error.reason, ssl.SSLCertVerificationError):
                raise
            raise Unverified(t("Das Zertifikat des Servers kann nicht geprüft werden.",
                               "The server’s certificate cannot be verified.")) from None

    try:
        # First as always, with the certificates the system trusts. Only where those cannot verify the Server, the
        # link's counts, for this connection alone. A handshake that fails sends nothing: the key has not left.
        result = send()
    except Unverified:
        if not certificate:
            raise
        # Beside the pairing, named by its content. Only `ca_file` in `connection.json` makes it trusted.
        kept = CONFIG.parent.absolute() / ("ca-" + hashlib.sha256(certificate.encode()).hexdigest()[:16] + ".pem")
        save_private(kept, certificate)
        config["ca_file"] = str(kept)
        result = send()
    if not isinstance(result, dict):
        raise ValueError(t("Ungültige Serverantwort.", "Invalid server answer."))
    # Which certificate a connection trusts is this desktop's decision, never the answer's.
    result.pop("ca_file", None)
    if "ca_file" in config:
        result["ca_file"] = config["ca_file"]
    if action != "decline":
        if result.get("protocol", 1) != 1:
            raise ValueError(t("Diese Serverversion benötigt ein neueres Lumen Desktop.",
                               "This server version needs a newer Lumen Desktop."))
        if result.get("server") != config["server"]:
            raise ValueError(t("Die Serveradresse der Antwort stimmt nicht mit der Anfrage überein.",
                               "The server address in the answer does not match the request."))
        fields = ("account", "email", "name") + (
            ("device_id", "token", "backup_token") if action == "approve" else ()
        )
        if not all(isinstance(result.get(k), str) and 0 < len(result[k]) <= 1000 for k in fields):
            raise ValueError(t("Unvollständige Serverantwort.", "Incomplete server answer."))
        key = result.get("seat_token")
        if action == "approve" and key is not None and not (
            isinstance(key, str) and 32 <= len(key) <= 200 and all(33 <= ord(c) <= 126 for c in key)
        ):
            raise ValueError(t("Unvollständige Serverantwort.", "Incomplete server answer."))
    return result


def device_inventory():
    """Report fixed, non-secret platform facts; never run downloaded commands."""
    root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "lumen"
    revision = "unknown"
    for path in (root / "install.json", Path("/usr/share/lumen/install.json")):
        try:
            candidate = json.loads(path.read_text()).get("revision", "")
            if re.fullmatch(r"[0-9a-f]{7,40}", candidate):
                revision = candidate
                break
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    try:
        system = platform.freedesktop_os_release().get("PRETTY_NAME", platform.system())
    except OSError:
        system = platform.system()
    return dict(
        connector="1.5.1",
        os=system[:120],
        architecture=platform.machine()[:40],
        lumen=revision,
        supported=["system_snapshot", "wake", "services", "update"],
    )


def system_access_allowed(config):
    # The local decision is bound to this connection, not merely to a server flag.
    try:
        local = read_config()
    except (OSError, ValueError, KeyError):
        return False
    if not all(local.get(key) == config.get(key) for key in ("server", "device_id", "token")):
        return False
    scope = dict(server=config.get("server"), device_id=config.get("device_id"))
    return local.get("system_access") in (
        {**scope, "version": 1},
        {**scope, "version": 2, "enabled": True},
    )


def initialize_system_access(config):
    """Upgrade legacy connections once; never overwrite a saved opt-out."""
    with (CONFIG.parent / "system-access.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        local = read_config()
        if not all(local.get(key) == config.get(key) for key in ("server", "device_id", "token")):
            raise ValueError(t("Die Serververbindung wurde geändert.", "The server connection has changed."))
        if "system_access" in local:
            return
        # In 1.3, disabling a granted pairing removed this marker. Preserve that choice.
        enabled = "system_read" not in local.get("capabilities", [])
        if enabled:
            rights = request(local, "/bridge/me").get("capabilities", [])
            if "desktop" not in rights:
                return
            if "system_read" not in rights:
                request(local, "/bridge/system-access", {"enabled": True})
        local["system_access"] = dict(
            server=local["server"], device_id=local["device_id"], version=2, enabled=enabled
        )
        save_private(CONFIG, json.dumps(local))


def set_system_access(enabled):
    with (CONFIG.parent / "system-access.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = read_config()
        if enabled:
            request(config, "/bridge/system-access", {"enabled": True})
        # Explicit opt-out remains effective locally even when the server is unreachable.
        config["system_access"] = dict(
            server=config["server"], device_id=config["device_id"], version=2, enabled=enabled
        )
        save_private(CONFIG, json.dumps(config))
        if not enabled:
            request(config, "/bridge/system-access", {"enabled": False})
    report_inventory(config)


def system_snapshot():
    from datetime import datetime, timezone

    files = Path(os.environ.get("LUMEN_DESKTOP_FILES", Path.home() / ".local/share/lumen/files"))
    if Path(__file__).with_name("system_data.py").is_file():
        files = Path(__file__).parent
    sys.path.insert(0, str(files))
    from system_data import Sampler

    sampler = Sampler()
    sampler.sample()
    time.sleep(0.25)
    value = sampler.sample()
    memory, disk, network = value.get("memory") or {}, value.get("disk") or {}, value.get("network") or {}
    return dict(
        measured=datetime.fromtimestamp(value["measured"], timezone.utc).isoformat(),
        cpu=value["cpu"],
        cores=value["cores"],
        memory_total=memory.get("total"),
        memory_used=memory.get("used"),
        disk_total=disk.get("total"),
        disk_used=disk.get("used"),
        receive=network.get("receive"),
        send=network.get("send"),
    )


def snapshot_request(config, identity):
    if not system_access_allowed(config):
        raise ValueError(t("Systemabfragen sind in der Serververbindung deaktiviert.",
                           "System queries are turned off for the server connection."))
    me = request(config, "/bridge/me")
    if not {"desktop", "system_read"} <= set(me.get("capabilities", [])):
        raise ValueError(t("Systemabfragen sind nicht freigegeben.", "System queries are not allowed."))
    action = request(config, "/bridge/actions/" + identity)
    if action.get("app") != "system_snapshot" or action.get("state") != "pending":
        raise ValueError(t("Ungültige Systemabfrage.", "Invalid system query."))
    claimed = request(
        config, "/bridge/actions/" + identity, dict(state="claimed", revision=action["revision"])
    )
    if claimed.get("replayed"):
        return
    result = system_snapshot()
    # Recheck both local and remote consent immediately before disclosure.
    if not system_access_allowed(config):
        raise ValueError(t("Systemfreigabe wurde widerrufen.", "System access was withdrawn."))
    me = request(config, "/bridge/me")
    if not {"desktop", "system_read"} <= set(me.get("capabilities", [])):
        raise ValueError(t("Systemfreigabe wurde widerrufen.", "System access was withdrawn."))
    request(
        config,
        "/bridge/actions/" + identity,
        dict(state="completed", revision=claimed["revision"], result=result),
    )


def report_inventory(config):
    initialize_system_access(config)
    try:
        request(config, "/bridge/inventory", {**device_inventory(), "status_access": system_access_allowed(config)})
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise


def connection_scope(config):
    """Bind private mirrors to credentials as well as origin; never persist the token."""
    if not isinstance(config.get("token"), str) or not config["token"]:
        raise ValueError(t("Geräteschlüssel fehlt.", "The device key is missing."))
    return hashlib.sha256(json.dumps(
        [config["server"], config.get("device_id", ""), config["token"]]
    ).encode()).hexdigest()


def synchronize(config):
    scope = connection_scope(config)
    if connection_scope(read_config()) != scope:
        raise ValueError(t("Die Serververbindung wurde geändert.", "The server connection has changed."))
    try:
        data = request(config, "/bridge/sync")
        cursor = data.get("memory_cursor")
        version = data.get("memory_version")
        while cursor:
            params = {"after": cursor}
            if version is not None:
                params["memory_version"] = version
            page = request(config, "/bridge/sync?" + urlencode(params))
            if page.get("memory_version") != version:
                raise ValueError(t("Gedächtnis während des Abgleichs geändert.", "Memory changed during synchronization."))
            data["memories"].extend(page["memories"])
            cursor = page.get("memory_cursor")
    except urllib.error.HTTPError as error:
        if error.code in (401, 403) and CONFIG.exists() and connection_scope(read_config()) == scope:
            # First: nothing below, as on a full disk, may leave commands running.
            if CONFIG == DEFAULT_CONFIG:
                stop_computer()
            if (ROOT / "memory.sqlite3").exists():
                with closing(sqlite3.connect(ROOT / "memory.sqlite3")) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    owner = db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_owner'").fetchone()
                    if not owner or db.execute("SELECT scope FROM memory_owner").fetchone() == (scope,):
                        for table in ("memories", "handoffs"):
                            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                                db.execute("DELETE FROM " + table)
            if CONFIG.exists() and read_config().get("token") == config.get("token"):
                # Preserve the old backup coordinates/key; a revoked connection can be paired again in the UI.
                save_disconnected(config)
                CONFIG.unlink()
                forget_seat()
                forget_kept()
        raise
    unified_notifications = False
    if ROOT == Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "lumen-server":
        candidates = [Path(__file__).parent, Path(os.environ.get('LUMEN_DESKTOP_FILES',Path.home()/'.local/share/lumen/files')), Path('/usr/share/lumen/files')]
        files = next((folder for folder in candidates if (folder/'notification_sync.py').is_file()), None)
        if files is not None:
            if str(files) not in sys.path: sys.path.insert(0,str(files))
            from notification_sync import synchronize as synchronize_notifications
            unified_notifications = synchronize_notifications(config,data,request,announce=announce_chat)
    notify = False
    with closing(sqlite3.connect(ROOT / "memory.sqlite3")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if connection_scope(read_config()) != scope:
            raise ValueError(t("Die Serververbindung wurde während des Abgleichs geändert.",
                               "The server connection changed during synchronization."))
        db.execute("CREATE TABLE IF NOT EXISTS memory_owner(scope TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS sync_state(source TEXT PRIMARY KEY,version TEXT)")
        previous_owner = db.execute("SELECT scope FROM memory_owner").fetchone()
        if previous_owner != (scope,):
            db.execute("DELETE FROM sync_state")
            # A new account must not inherit acknowledgement IDs from the old one.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='notifications'").fetchone():
                db.execute("DELETE FROM notifications")
        db.execute("DELETE FROM memory_owner")
        db.execute("INSERT INTO memory_owner VALUES (?)", (scope,))
        if version:
            incoming = tuple(int(x) for x in version.split(":"))
            if len(incoming) != 2:
                raise ValueError(t("Ungültige Abgleich-Version.", "Invalid synchronization version."))
            previous = db.execute(
                "SELECT version FROM sync_state WHERE source=?", (scope,)
            ).fetchone()
            if previous and any(a < b for a, b in zip(incoming, map(int, previous[0].split(":")))):
                raise ValueError(t("Veralteter Abgleich wurde verworfen.", "An outdated synchronization was discarded."))
            db.execute("INSERT OR REPLACE INTO sync_state VALUES (?,?)", (scope, version))
        db.execute(
            "CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY,title TEXT,body TEXT,revision INT,source TEXT)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY,title TEXT,task_id TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS handoffs(id TEXT PRIMARY KEY,payload TEXT)")
        db.execute("DELETE FROM memories")
        db.executemany(
            "INSERT INTO memories VALUES (?,?,?,?,?)",
            [(m["id"], m["title"], m["body"], m["revision"], config["server"]) for m in data["memories"]],
        )
        db.execute("DELETE FROM handoffs")
        db.executemany("INSERT INTO handoffs VALUES (?,?)", [(t["id"], json.dumps(t)) for t in data["tasks"]])
        for n in data["notifications"]:
            inserted = db.execute(
                "INSERT OR IGNORE INTO notifications VALUES (?,?,?)", (n["id"], n["title"], n["task_id"])
            ).rowcount
            notify = notify or bool(inserted)
    if notify and not unified_notifications and shutil.which("notify-send"):
        # The inbox is committed before the best-effort OS notification and server acknowledgement.
        try:
            subprocess.run(
                ["notify-send", "Lumen Server", t("Ein neuer Bericht ist bereit.", "A new report is ready.")],
                check=False,
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    (ROOT / "memory.sqlite3").chmod(0o600)
    if data["notifications"]:
        request(config, "/bridge/ack", {"notification_id": max(n["id"] for n in data["notifications"])})
    if version and "memory" in data.get("capabilities", []):
        request(config, "/bridge/sync-complete", {"version": version})
    desktop_requests(config, data["tasks"])
    return {"memories": len(data["memories"]), "pending_desktop_tasks": len(data["tasks"])}


def receive_artifact(config, action, *, job=None):
    """Claim once and download one authenticated immutable object into a private cache."""

    def check():
        if job is not None:
            job.check()

    extensions = {
        "text/plain": ".txt",
        "text/markdown": ".md",
        "application/pdf": ".pdf",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    if action.get("mime") not in extensions or not 0 <= action.get("size", -1) <= 64 * 1024**2:
        raise ValueError(t("Dateityp oder Größe ist nicht freigegeben.", "This file type or size is not allowed."))
    identity = str(UUID(action["id"]))
    file_id = str(UUID(action["file_id"]))
    action_revision = action["revision"]
    temporary = None
    fresh_claim = False
    try:
        check()
        claimed = request(
            config, "/bridge/actions/" + identity, dict(state="claimed", revision=action_revision)
        )
        replayed = claimed.get("replayed")
        if not replayed:
            revision = claimed["revision"]
            if type(revision) is not int or type(action_revision) is not int or revision != action_revision + 1:
                raise ValueError(t("Die Übernahme wurde nicht bestätigt.", "Claiming the request was not confirmed."))
            fresh_claim = True
        check()
        if replayed:
            raise ValueError(t("Diese Anfrage wurde bereits übernommen. Bitte neu senden.",
                               "This request was already claimed. Please send it again."))
        folder = ROOT / "received"
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / (file_id + extensions[action["mime"]])
        check()
        # The service creates it (0600), removes it when the download fails or is cancelled.
        temporary = str(folder / (".receive-" + secrets.token_hex(8)))
        received = _receive(config, "/bridge/artifacts/" + file_id, temporary, action["size"], check)
        check()
        if received["size"] != action["size"] or received["sha256"] != action["sha256"]:
            raise ValueError(t("Die Datei wurde verändert.", "The file was changed."))
        check()
        latest = request(config, "/bridge/actions/" + identity)
        check()
        if latest.get("state") != "claimed" or latest.get("revision") != revision:
            from lumen_i18n import tr
            raise ValueError(tr("Die Erlaubnis ist nicht mehr gültig."))
        check()
        os.replace(temporary, target)
        temporary = None
        check()
        return dict(path=str(target), revision=revision, id=identity)
    except Exception:
        if fresh_claim:
            try:
                request(config, "/bridge/actions/" + identity, dict(state="failed", revision=revision))
            except (OSError, ValueError):
                pass
        raise
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)


def send_wake_packet(profile):
    """Fixed 102-byte packet, only to a verified directly attached LAN broadcast."""
    if (
        not isinstance(profile, dict)
        or not isinstance(profile.get("mac"), str)
        or not isinstance(profile.get("broadcast"), str)
    ):
        raise ValueError("Invalid wake profile")
    mac = profile["mac"]
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac):
        raise ValueError("Invalid wake MAC")
    raw = bytes.fromhex(mac.replace(":", ""))
    if not any(raw) or raw[0] & 1:
        raise ValueError("Invalid wake MAC")
    destination = IPv4Address(profile["broadcast"])
    interfaces = json.loads(
        subprocess.run(
            ["ip", "-j", "-4", "addr", "show", "up"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
    )
    sources = set()
    for interface in interfaces:
        if "LOOPBACK" in interface.get("flags", []):
            continue
        for address in interface.get("addr_info", []):
            if address.get("family") != "inet" or address.get("broadcast") != str(destination):
                continue
            local = IPv4Interface(str(address["local"]) + "/" + str(address["prefixlen"]))
            if local.network.broadcast_address == destination and not local.ip.is_loopback:
                sources.add(str(local.ip))
    if len(sources) != 1:
        raise ValueError("Wake network is not uniquely attached to this relay")
    packet = b"\xff" * 6 + raw * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        sender.settimeout(3)
        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sender.bind((sources.pop(), 0))
        if sender.sendto(packet, (str(destination), 9)) != len(packet):
            raise OSError("Incomplete wake packet")


def wake_request(config, identity):
    action = request(config, "/bridge/actions/" + identity)
    if action.get("app") != "wake" or action.get("state") != "pending":
        raise ValueError("Invalid wake request")
    claimed = request(
        config, "/bridge/actions/" + identity, dict(state="claimed", revision=action["revision"])
    )
    try:
        # Recheck current rights/config immediately before the irreversible send.
        latest = request(config, "/bridge/actions/" + identity)
        if latest.get("state") != "claimed" or latest.get("revision") != claimed["revision"]:
            raise ValueError("Wake request changed")
        send_wake_packet(latest["wake_profile"])
    except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        request(config, "/bridge/actions/" + identity, dict(state="failed", revision=claimed["revision"]))
        raise
    # A lost completion receipt must never replay the packet or claim success.
    request(config, "/bridge/actions/" + identity, dict(state="completed", revision=claimed["revision"]))


def check_services(report=None):
    services = ("lumen-server-connector.service", "lumen-watch.service", "lumen-jobs.service")
    checks = {}
    if report:
        report(checks, services[0])
    for index, service in enumerate(services):
        check = dict(state="unknown", load="unknown", expected="unknown")
        try:
            reply = subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    "--property=LoadState,ActiveState,UnitFileState,Type,Result",
                    service,
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
            values = dict(line.split("=", 1) for line in reply.stdout.splitlines() if "=" in line)
            if reply.returncode == 0 or values.get("LoadState") == "not-found":
                state, load = values.get("ActiveState"), values.get("LoadState")
                oneshot = values.get("Type") == "oneshot"
                if oneshot and values.get("Result") not in (None, "", "success"):
                    state = "failed"
                check = dict(
                    state=state
                    if state in ("active", "inactive", "failed", "activating", "deactivating")
                    else "unknown",
                    load=load if load in ("loaded", "not-found", "error") else "unknown",
                    expected="on-demand"
                    if oneshot and values.get("Result") == "success" and load == "loaded"
                    else "running"
                    if service == services[0] or values.get("UnitFileState") in ("enabled", "enabled-runtime")
                    else "optional"
                    if values.get("UnitFileState") in ("disabled", "masked", "masked-runtime")
                    else "unknown",
                )
        except (OSError, subprocess.SubprocessError):
            pass  # A failed read is reported as unknown, never as a healthy service.
        checks[service] = check
        if report:
            report(checks, services[index + 1] if index + 1 < len(services) else None)
    return dict(operation="services", services={name: value["state"] for name, value in checks.items()})


def management_result(data):
    operation = data.get("operation")
    if operation not in ("services", "restart-watch", "restart-jobs", "update-check", "update-apply"):
        raise ValueError("Unknown management operation")
    if operation == "services":
        return check_services()
    services = ("lumen-watch.service", "lumen-jobs.service", "lumen-server-connector.service")
    if operation.startswith("restart-"):
        service = {"restart-watch": services[0], "restart-jobs": services[1]}[operation]
        subprocess.run(
            ["systemctl", "--user", "restart", service], capture_output=True, timeout=30, check=True
        )
    if operation in ("services", "restart-watch", "restart-jobs"):
        states = {}
        for service in services:
            value = subprocess.run(
                ["systemctl", "--user", "show", "--property=ActiveState", "--value", service],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            states[service] = (
                value
                if value in ("active", "inactive", "failed", "activating", "deactivating")
                else "unknown"
            )
        return dict(operation=operation, services=states)
    data_root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    helper = Path(__file__).with_name("updater_data.py")
    if not helper.exists():
        helper = data_root / "lumen/files/updater_data.py"
    if not helper.is_file():
        raise ValueError("Updater unavailable")
    command = [sys.executable, str(helper), "check" if operation == "update-check" else "apply"]
    if operation == "update-apply":
        revision = data.get("revision")
        if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("Missing checked revision")
        command += ["--revision", revision]
    # Reuse the updater's lock, revision check and installation paths. No OS updates.
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            code = proc.wait(timeout=1200)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise
        output.seek(0)
        raw = output.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Update result too large")
    version = data.get("revision")
    reason = None
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if code:
            # The connector runs in the background. Show the worker's terminal
            # message on this PC; private paths do not belong in a server receipt.
            reason = event.get("error")
            if isinstance(reason, str) and reason:
                break
            if event.get("finished") and event.get("success") is False and isinstance(event.get("message"), str):
                raise ValueError(event["message"])  # apply already posted the local notification
        elif operation == "update-check" and isinstance(event.get("plan"), dict):
            version = event["plan"].get("revision")
    if code:
        from lumen_i18n import tr
        if not isinstance(reason, str) or not reason.strip():
            reason = tr('Der Update-Vorgang wurde mit Code {0} beendet.', code)
        from lumen_notifications import announce
        announce("Lumen Updater", operation, tr('Aktualisierung braucht deine Aufmerksamkeit'), reason,
                 target="app:updater", attention=True, revision=time.time_ns())
        raise ValueError(reason)
    if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{40}", version):
        raise ValueError("Missing update receipt")
    return dict(operation=operation, version=version)


def management_access(config, action):
    rights = set(request(config, "/bridge/me").get("capabilities", []))
    if "manage" not in rights and not (
        {"desktop", "system_read"} <= rights
        and system_access_allowed(config)
        and action.get("management", {}).get("operation") in ("services", "update-check")
    ):
        raise ValueError(t("Verwaltungsaktion nicht freigegeben.", "This management action is not allowed."))


def management_request(config, identity):
    action = request(config, "/bridge/actions/" + identity)
    if action.get("app") != "management" or action.get("state") != "pending":
        raise ValueError("Invalid management request")
    claimed = request(
        config, "/bridge/actions/" + identity, dict(state="claimed", revision=action["revision"])
    )
    try:
        latest = request(config, "/bridge/actions/" + identity)
        if latest.get("state") != "claimed" or latest.get("revision") != claimed["revision"]:
            raise ValueError("Management request changed")
        management_access(config, latest)
        if latest["management"]["operation"] == "services":

            def report(checks, current):
                management_access(config, latest)
                request(
                    config,
                    "/bridge/actions/" + identity + "/progress",
                    dict(revision=claimed["revision"], checks=checks, current=current),
                )

            result = check_services(report)
        else:
            result = management_result(latest["management"])
        management_access(config, latest)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        request(config, "/bridge/actions/" + identity, dict(state="failed", revision=claimed["revision"]))
        raise
    request(
        config,
        "/bridge/actions/" + identity,
        dict(state="completed", revision=claimed["revision"], result=result),
    )


_delivery_children = {}


def accept_delivery(key, option, identity):
    """A started child claims its durable intent once, before showing a dialog or acting."""
    scope = connection_scope(read_config())
    with closing(sqlite3.connect(ROOT / "memory.sqlite3")) as db, db:
        row = db.execute("SELECT option, identity FROM desktop_request_starts WHERE id=? AND scope=?", (key, scope)).fetchone()
        if row != (option, identity):
            return False
        accepted = db.execute("INSERT OR IGNORE INTO desktop_requests VALUES (?)", (key,)).rowcount == 1
        db.execute("DELETE FROM desktop_request_starts WHERE id=?", (key,))
        return accepted


def desktop_requests(config, tasks=(), *, wait=False):
    try:
        requests = request(config, "/bridge/actions?wait=1" if wait else "/bridge/actions")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        raise
    scope = connection_scope(config)
    desired = []
    for action in requests:
        identity = str(UUID(action["id"]))
        option = {"management": "--management", "wake": "--wake", "system_snapshot": "--snapshot"}.get(action.get("app"), "--launch" if action.get("app") else "--artifact")
        desired.append((identity, option, identity))
    for task in tasks:
        if task["kind"] == "assistant":
            identity = str(UUID(task["id"]))
            desired.append((identity + ":" + str(int(task["generation"])), "--handoff", identity))
    immediate = []
    with closing(sqlite3.connect(ROOT / "memory.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS desktop_requests(id TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS desktop_request_starts(id TEXT PRIMARY KEY, option TEXT NOT NULL, identity TEXT NOT NULL, scope TEXT NOT NULL)")
        for key, option, identity in desired:
            if option in ("--wake", "--snapshot"):
                # These server-claimed operations already expose uncertain execution; never repeat a wake packet.
                if db.execute("INSERT OR IGNORE INTO desktop_requests VALUES (?)", (key,)).rowcount:
                    immediate.append((option, identity))
            else:
                db.execute("INSERT OR IGNORE INTO desktop_request_starts SELECT ?,?,?,? WHERE NOT EXISTS(SELECT 1 FROM desktop_requests WHERE id=?)", (key, option, identity, scope, key))
        pending = db.execute("SELECT id,option,identity FROM desktop_request_starts WHERE scope=? ORDER BY rowid", (scope,)).fetchall()
    (ROOT / "memory.sqlite3").chmod(0o600)
    for key, option, identity in pending:
        previous = _delivery_children.get(key)
        if previous is not None and previous.poll() is None:
            continue
        # Only the child acknowledges; a crash here leaves a retryable intent, and duplicate children cannot both claim it.
        if option == "--management":
            arguments = [sys.executable, str(Path(__file__).resolve()), "--config-dir", str(ROOT), "manage-action", identity, "--delivery", key]
            _delivery_children[key] = subprocess.Popen(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            arguments = [sys.executable, str(Path(__file__).with_name("lumen_connect_gui.py")), "--config-dir", str(ROOT), "--delivery", key, option, identity]
            _delivery_children[key] = lumen_service.window(arguments)
    for key in list(_delivery_children):
        if _delivery_children[key].poll() is not None:
            del _delivery_children[key]
    for option, identity in immediate:
        try:
            if option == "--snapshot":
                snapshot_request(config, identity)
            else:
                wake_request(config, identity)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            print(t("Systemanfrage nicht abgeschlossen; Freigabe und Verbindung prüfen. Kein ungeprüfter Wiederholungsversuch.",
                    "System request not completed; check the permission and the connection. It is not retried unchecked."),
                  file=sys.stderr)


def restic(config, args):
    if not shutil.which("restic"):
        raise RuntimeError(t("Bitte restic installieren, um Sicherungen zu nutzen.", "Please install restic to use backups."))
    env = os.environ.copy()
    env.update(
        RESTIC_REPOSITORY="rest:" + config["server"] + "/backup/" + config["device_id"] + "/",
        RESTIC_PASSWORD_FILE=str(ROOT / "backup.key"),
        RESTIC_REST_USERNAME=config["device_id"],
        RESTIC_REST_PASSWORD=config["backup_token"],
    )
    command = ["restic"]
    if config.get("ca_file"):
        command += ["--cacert", config["ca_file"]]
    subprocess.run(command + args, env=env, check=True)


_DATA_PROCESS = None
_DATA_NEXT = 0


def sync_data():
    """One bounded pass and one status per area; retries run without open windows."""
    global _DATA_PROCESS, _DATA_NEXT
    if _DATA_PROCESS and _DATA_PROCESS.poll() is None: return
    if time.monotonic() < _DATA_NEXT: return
    _DATA_NEXT = time.monotonic() + 60
    helper = Path(__file__).with_name("sync_settings.py")
    if not helper.exists():
        helper = Path.home()/".local/share/lumen/files/sync_settings.py"
    if not helper.exists():
        sync_memory(); sync_drive()
        return
    _DATA_PROCESS = subprocess.Popen([sys.executable, str(helper)], stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        _DATA_PROCESS.stdin.write(b'{"action":"sync"}')
        _DATA_PROCESS.stdin.close()
    except (BrokenPipeError, OSError): pass


_NOTES_PROCESSES = {}
_DRIVE_PROCESS = None
_DRIVE_NEXT = 0


def sync_drive():
    global _DRIVE_PROCESS, _DRIVE_NEXT
    if time.monotonic() < _DRIVE_NEXT:
        return
    if _DRIVE_PROCESS is not None and _DRIVE_PROCESS.poll() is None:
        return
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    helper = Path(__file__).with_name("drive_sync.py")
    if not helper.exists():
        helper = data / "lumen/files/drive_sync.py"
    if helper.exists() and (data / "lumen-drive/sync.json").exists():
        _DRIVE_NEXT = time.monotonic() + 60
        _DRIVE_PROCESS = subprocess.Popen(
            [sys.executable, str(helper)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def sync_memory():
    """Keep the opted-in memory helper; User Notes are owned by the Server app."""
    helper_name="memory_sync.py"
    process = _NOTES_PROCESSES.get(helper_name)
    if process is not None and process.poll() is None:
        return
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    helper = Path(__file__).with_name(helper_name)
    if not helper.exists():
        helper = data / "lumen/files" / helper_name
    state = Path(
        os.environ.get(
            "LUMEN_DATA", str(Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "lumen")
        )
    )
    if not helper.exists() or not (state / "lumen.sqlite3").exists():
        return
    _NOTES_PROCESSES[helper_name] = subprocess.Popen(
        [sys.executable, str(helper)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def watch_notices():
    """Notices the moment the Server has them, between the full synchronizations: a thread for the event channel
    that lumen-service holds. None where notification_sync has not run or the account sees no notices."""
    sync = sys.modules.get("notification_sync")
    if sync is None or not sync.live():
        return None
    thread = threading.Thread(target=follow_events, args=(sync,), daemon=True)
    thread.start()
    return thread


def follow_events(sync):
    """Runs the notification synchronization for every change `bridge.events` reports. Returns when the channel
    ends (the network, a Server without it, a changed or removed pairing); the caller starts the next one after a
    full synchronization."""
    try:
        opened = CONFIG.stat().st_mtime_ns
        config = read_config()

        def same():
            if CONFIG.stat().st_mtime_ns != opened:
                raise ConnectionAbortedError("The server connection changed")

        with closing(lumen_service.stream(dict(op="bridge.events", **_connection(config)), math.inf, same)) as lines:
            for line in lines:
                if not line.get("changed"):
                    return
                same()
                try:
                    sync.changed(config, request, announce=announce_chat)
                # The channel stays; the next change or full synchronization brings it.
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, http.client.HTTPException):
                    pass
    except (OSError, ValueError):
        pass


def serve_programs(running):
    """The programs the person entered for Lumen: the service's own command passes the Server's requests to them
    (native/service/src/programs.rs). It ends when its input closes, so with this watcher; one that ended is
    started again."""
    if running and running.poll() is None:
        return running
    try:
        return subprocess.Popen([lumen_service.program(), "server-programs", "run"], stdin=subprocess.PIPE)
    except (OSError, ValueError):
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config-dir", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    pair = sub.add_parser("pair")
    pair.add_argument("--file", type=Path, help=t("Exportierter Verbindungsschlüssel (JSON)", "Exported connection key (JSON)"))
    pair.add_argument("--ca-file", type=Path)
    sub.add_parser("sync")
    sub.add_parser("watch")
    management = sub.add_parser("manage-action")
    management.add_argument("--delivery")
    management.add_argument("id", type=UUID)
    sub.add_parser("mcp-config")
    sub.add_parser("backup-init")
    task = sub.add_parser("task")
    task.add_argument("prompt")
    task.add_argument("--idempotency-key", required=True)
    status = sub.add_parser("status")
    status.add_argument("id")
    backup = sub.add_parser("backup")
    backup.add_argument("paths", nargs="+", type=Path)
    restore = sub.add_parser("restore")
    restore.add_argument("snapshot")
    restore.add_argument("target", type=Path)
    sub.add_parser("snapshots")
    sub.add_parser("check")
    args = p.parse_args()
    global ROOT, CONFIG
    if args.config_dir:
        ROOT = args.config_dir.resolve()
        CONFIG = ROOT / "connection.json"
    if args.command == "pair":
        raw = (
            args.file.read_text()
            if args.file
            else getpass.getpass(t("Verbindungsschlüssel (JSON, Eingabe verborgen): ", "Connection key (JSON, input hidden): "))
        )
        cfg = json.loads(raw)
        for key in ("server", "device_id", "token", "backup_token"):
            if not isinstance(cfg.get(key), str):
                raise ValueError(t("Unvollständiger Verbindungsschlüssel.", "Incomplete connection key."))
        if args.ca_file:
            cfg["ca_file"] = str(args.ca_file.resolve())
        # Validate before touching an existing connection.
        url = urlsplit(cfg["server"])
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.path
            or url.query
            or url.fragment
        ):
            raise ValueError(t("Eine HTTPS-Adresse ist erforderlich.", "An HTTPS address is required."))
        if request(cfg, "/bridge/me")["device_id"] != cfg["device_id"]:
            raise ValueError(t("Gerätekennung stimmt nicht.", "The device ID does not match."))
        if CONFIG.exists():
            raise ValueError(t("Bereits verbunden. Für ein weiteres Profil --config-dir verwenden.",
                               "Already connected. Use --config-dir for another profile."))
        cfg["system_access"] = dict(
            server=cfg["server"],
            device_id=cfg["device_id"],
            version=2,
            enabled="system_read" in request(cfg, "/bridge/me").get("capabilities", []),
        )
        save_private(CONFIG, json.dumps(cfg))
        # An exported key has no conversation key of its own; one of an earlier pairing must not outlive it.
        forget_seat()
        print(t("Verbunden.", "Connected."))
        return
    cfg = read_config()
    if args.command == "manage-action":
        if args.delivery and not accept_delivery(args.delivery, "--management", str(args.id)):
            return
        management_request(cfg, str(args.id))
    elif args.command == "sync":
        print(json.dumps(synchronize(cfg)))
    elif args.command == "watch":
        programs = notices = None
        while True:
            # Custom connector profiles must never sync the default personal data, nor offer the programs
            # entered for it.
            if not args.config_dir:
                sync_data()
                programs = serve_programs(programs)
            try:
                cfg = read_config()
                report_inventory(cfg)
                synchronize(cfg)
                if not (notices and notices.is_alive()):
                    notices = watch_notices()
            except urllib.error.HTTPError as error:
                if error.code in (401, 403):
                    if CONFIG == DEFAULT_CONFIG:
                        stop_computer()
                    print(t("Serverzugriff beendet. Erneutes Verbinden ist im Server möglich.",
                            "Server access ended. You can connect again on the server."), file=sys.stderr)
                    return
                print(t("Server nicht erreichbar; neuer Versuch in 30 Sekunden.",
                        "Server unreachable; trying again in 30 seconds."), file=sys.stderr)
            # sqlite3.Error: a full disk must not end the connection, and with it the commands' answers.
            except (urllib.error.URLError, OSError, ValueError, sqlite3.Error):
                print(t("Verbindung unterbrochen; neuer Versuch in 30 Sekunden.",
                        "Connection interrupted; trying again in 30 seconds."), file=sys.stderr)
            # Keep the ordinary action queue responsive between full synchronizations.
            next_sync = time.monotonic() + 30
            while time.monotonic() < next_sync:
                started = time.monotonic()
                try:
                    desktop_requests(read_config(), wait=True)
                except (urllib.error.URLError, OSError, ValueError, sqlite3.Error):
                    time.sleep(max(0, next_sync - time.monotonic()))
                    break
                # Earlier servers return immediately. Bound their request rate as well.
                time.sleep(max(0, 1 - (time.monotonic() - started)))
    elif args.command == "task":
        print(
            json.dumps(
                request(
                    cfg,
                    "/bridge/tasks",
                    {
                        "prompt": args.prompt,
                        "idempotency_key": args.idempotency_key,
                    },
                )
            )
        )
    elif args.command == "status":
        print(json.dumps(request(cfg, "/bridge/tasks/" + args.id)))
    elif args.command == "mcp-config":
        # Save secret-bearing config privately, don't print it into logs/chat history.
        path = ROOT / "opencode-mcp.json"
        save_private(
            path,
            json.dumps(
                {
                    "mcp": {
                        "lumen-server": {
                            "type": "remote",
                            "url": cfg["server"] + "/mcp/",
                            "headers": {"Authorization": "Bearer " + cfg["token"]},
                        }
                    }
                },
                indent=2,
            ),
        )
        print(t("MCP-Konfiguration gespeichert: ", "MCP configuration saved: ") + str(path))
    elif args.command == "backup-init":
        key = ROOT / "backup.key"
        if not key.exists():
            save_private(key, secrets.token_urlsafe(48))
        restic(cfg, ["init"])
        print(t("Wiederherstellungsschlüssel separat sicher verwahren: ", "Keep the recovery key safe, in a separate place: ")
              + str(key))
    elif args.command == "backup":
        paths = [str(path.resolve(strict=True)) for path in args.paths]
        restic(cfg, ["backup", "--"] + paths)
        request(cfg, "/bridge/backup-complete", {})
        print(t("Sicherung abgeschlossen.", "Backup completed."))
    elif args.command == "restore":
        target = args.target.resolve()
        if target.exists() and any(target.iterdir()):
            raise ValueError(t("Wiederherstellungsziel muss leer sein.", "The restore target must be empty."))
        restic(cfg, ["restore", args.snapshot, "--target", str(target)])
    elif args.command == "snapshots":
        restic(cfg, ["snapshots"])
    elif args.command == "check":
        restic(cfg, ["check", "--read-data"])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, urllib.error.URLError, subprocess.CalledProcessError) as e:
        print(
            t("Lumen-Verbindung: ", "Lumen connection: ")
            + (str(e) if not isinstance(e, urllib.error.HTTPError)
               else t(f"Server meldet HTTP {e.code}.", f"The server answered HTTP {e.code}.")),
            file=sys.stderr,
        )
        sys.exit(1)
