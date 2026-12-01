#!/usr/bin/env python3
"""Two synthetic desktop profiles against this installation's staging origin only."""
# Manuell: benutzt die installierte Lumen-Version; Agenten starten es nicht in Prüfläufen.

import argparse
from datetime import datetime, timezone
from contextlib import contextmanager
import fcntl
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://lumen-staging.example.com"
DEFAULT_STATE = Path(os.environ.get("LUMEN_SIMULATOR_STATE", str(Path.home() / ".local/state/lumen-staging-simulator")))
NATIVE = Path(os.environ.get("LUMEN_SIMULATOR_NATIVE_DIR", str(ROOT.parent / "lumen-desktop-workbench/files")))
RIGHTS = ["desktop", "system_read", "drive", "projects", "notes", "backup", "vault_sync"]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    os.replace(temporary, path)


def check_profile(config):
    if config.get("server") != ORIGIN or config.get("simulator") != "lumen-staging-v1":
        raise ValueError("Nur markierte Lumen-Staging-Testprofile sind erlaubt.")


def environment(home):
    # No inherited session bus, personal paths, model keys, proxies or Python hooks.
    return dict(
        PATH="/usr/bin:/bin",
        HOME=str(home),
        LANG="C.UTF-8",
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_STATE_HOME=str(home / "state"),
        LUMEN_DATA=str(home / "store"),
        LUMEN_TOOLS_DATA=str(home / "tools"),
        LUMEN_LANGUAGE="de",
        QT_QPA_PLATFORM="offscreen",
    )


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class API:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(self.jar))
        self.headers = {"Origin": ORIGIN, "Content-Type": "application/json"}

    def call(self, path, body=None, method=None):
        if not path.startswith(("/api/", "/bridge/")) or ".." in path:
            raise ValueError("Ungültiger Simulator-Endpunkt.")
        req = urllib.request.Request(
            ORIGIN + path,
            headers=self.headers,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
        )
        with self.opener.open(req, timeout=30) as response:
            return json.load(response)

    def login(self, credentials):
        result = self.call("/api/auth/login", {k: credentials[k] for k in ("email", "password")})
        self.headers["X-Lumen-CSRF"] = result["csrf"]


class Simulator:
    def __init__(self, root=DEFAULT_STATE):
        self.root = Path(root).absolute()
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise ValueError("Simulatorpfad darf keinen symbolischen Link enthalten.")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.stat().st_uid != os.getuid() or self.root.stat().st_mode & 0o077:
            raise ValueError("Simulatorverzeichnis muss dir gehören und Modus 0700 haben.")
        self.api = API()

    @contextmanager
    def locked(self):
        with (self.root / "simulator.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def account(self):
        value = json.loads((self.root / "account.json").read_text())
        check_profile(value)
        if not value["email"].startswith("desktop-simulator-") or not value["email"].endswith(
            "@test.invalid"
        ):
            raise ValueError("Ein eigenes synthetisches Konto ist erforderlich.")
        return value

    def login(self):
        account = self.account()
        cache = self.root / "session.json"
        if cache.exists():
            self.api.headers.update(json.loads(cache.read_text()))
        try:
            me = self.api.call("/api/me")
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise
            self.api.headers.pop("Cookie", None)
            self.api.login(account)
            self.api.headers["Cookie"] = "; ".join(c.name + "=" + c.value for c in self.api.jar)
            save(cache, {k: self.api.headers[k] for k in ("Cookie", "X-Lumen-CSRF")})
            me = self.api.call("/api/me")
        if me["user"]["email"] != account["email"] or me["user"]["admin"]:
            raise ValueError("Falsches Konto: Simulator benötigt sein eigenes Nicht-Admin-Konto.")
        if account.get("user_id", me["user"]["id"]) != me["user"]["id"]:
            raise ValueError("Die Simulator-Kontoidentität wurde geändert.")
        if "user_id" not in account:
            account["user_id"] = me["user"]["id"]
            save(self.root / "account.json", account)
        return me

    def setup(self, admin_file):
        if not (self.root / "account.json").exists():
            if admin_file is None:
                raise ValueError("Erste Einrichtung benötigt --admin-file mit dem Staging-Zugang.")
            admin = API()
            admin.login(json.loads(Path(admin_file).read_text()))
            try:
                invitation = admin.call("/api/people/invitations", {})
            finally:
                admin.call("/api/auth/logout", {})
            account = dict(
                server=ORIGIN,
                simulator="lumen-staging-v1",
                email="desktop-simulator-" + uuid4().hex[:12] + "@test.invalid",
                password=secrets.token_urlsafe(32),
                name="Lumen Desktop Simulator · Staging",
                invitation=invitation["token"],
            )
            save(self.root / "account.json", account)
        account = self.account()
        if account.get("invitation"):
            try:
                self.api.login(account)
            except urllib.error.HTTPError as error:
                if error.code != 401:
                    raise
                response = self.api.call(
                    "/api/auth/accept",
                    {
                        **{k: account[k] for k in ("email", "password", "name")},
                        "token": account["invitation"],
                    },
                )
                self.api.headers["X-Lumen-CSRF"] = response["csrf"]
            del account["invitation"]
            save(self.root / "account.json", account)
        self.login()
        for slot in ("A", "B"):
            self.pair(slot)
            self.worker(slot, "setup")
        return {"ready": True, "server": ORIGIN, "profiles": ["A", "B"]}

    def home(self, slot):
        if slot not in ("A", "B", "lifecycle"):
            raise ValueError("Unbekanntes Testprofil.")
        home = self.root / slot
        if home.is_symlink() or home.resolve() != home:
            raise ValueError("Testprofil darf kein symbolischer Link sein.")
        home.mkdir(exist_ok=True, mode=0o700)
        return home

    def config(self, slot):
        value = json.loads(self.connection_path(slot).read_text())
        check_profile(value)
        if value.get("email") != self.account()["email"]:
            raise ValueError("Desktop-Profil gehört nicht zum Simulator-Konto.")
        return value

    def connection_path(self, slot):
        home = self.home(slot)
        path = home / "config/lumen-server/connection.json"
        if path.resolve() != path:
            raise ValueError("Testverbindung darf keinen symbolischen Link enthalten.")
        return path

    def pair(self, slot):
        path = self.connection_path(slot)
        if path.exists():
            self.config(slot)
            return
        pending = self.api.call(
            "/api/device-pairings", dict(name="Lumen Simulator " + slot + " · Staging", capabilities=RIGHTS)
        )
        approval = {k: pending[k] for k in ("id", "code")}
        preview = self.api.call("/bridge/pairings/preview", approval)
        if preview["server"] != ORIGIN or preview["email"] != self.account()["email"]:
            raise ValueError("Kopplungsidentität stimmt nicht überein.")
        config = self.api.call("/bridge/pairings/approve", approval)
        check_profile({**config, "simulator": "lumen-staging-v1"})
        config.update(
            simulator="lumen-staging-v1",
            system_access=dict(server=ORIGIN, device_id=config["device_id"], version=2, enabled=True),
        )
        save(path, config)

    def worker(self, slot, action, **values):
        self.config(slot)
        result = subprocess.run(
            ["/usr/bin/python", str(ROOT / "scripts/staging_desktop_worker.py"), str(NATIVE), action],
            input=json.dumps({**values, "account_id": self.account()["user_id"]}),
            text=True,
            capture_output=True,
            timeout=240,
            cwd=self.home(slot),
            env=environment(self.home(slot)),
        )
        if result.returncode:
            # Child errors deliberately contain no response body, credentials or native stderr.
            raise RuntimeError(f"Desktop {slot}/{action}: " + result.stdout.strip()[-600:])
        return json.loads(result.stdout)

    def bridge(self, config, path, body=None):
        check_profile(config)
        api = API()
        api.headers["Authorization"] = "Bearer " + config["token"]
        return api.call(path, body)

    def test(self):
        report = dict(server=ORIGIN, measured=datetime.now(timezone.utc).isoformat(), checks=[])
        sources = [
            ROOT / "desktop/lumen_connect.py",
            *(
                NATIVE / (name + ".py")
                for name in ("projects_sync", "wissen_sync", "drive_sync", "vault_sync")
            ),
        ]
        report["client_sources"] = {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources
        }
        tag = uuid4().hex[:12]
        for slot in ("A", "B"):
            self.worker(slot, "setup")

        def check(name, operation):
            try:
                detail = operation()
                status = "PASS"
            except Exception as error:
                import traceback
                frame = traceback.extract_tb(error.__traceback__)[-1]
                detail = str(error) if isinstance(error, RuntimeError) else type(error).__name__ + " at " + Path(frame.filename).name + ":" + str(frame.lineno) + (": " + str(error) if isinstance(error, AssertionError) else "")
                if isinstance(error, urllib.error.HTTPError):
                    detail += " " + str(error.code)
                status = "FAIL"
            report["checks"].append(dict(name=name, status=status, detail=detail))
            save(self.root / "last-report.json", report)

        def replication():
            fixture = self.worker("A", "seed", tag=tag)
            self.worker("B", "tick")
            received = self.worker("B", "observe", **fixture)
            assert received["project"] == "Desktop " + tag, "Project replication mismatch"
            assert received["drive"] == "Desktop " + tag, "Drive replication mismatch"
            assert "Desktop " + tag in received["note"]
            project = self.api.call("/api/project-collections/" + fixture["project"])["project"]
            self.api.call(
                "/api/project-collections/" + fixture["project"],
                dict(title=project["title"], notes="Server " + tag, revision=project["revision"]),
                "PUT",
            )
            self.worker("A", "edit-offline", **fixture)
            document = self.api.call("/api/documents/" + fixture["note"])
            self.api.call(
                "/api/documents/" + fixture["note"],
                dict(title="Lumen Simulator " + tag, body="Server " + tag, revision=document["revision"]),
                "PATCH",
            )
            result = self.worker("A", "tick")
            assert len(result["note_conflicts"]) == 1
            local = self.worker("A", "observe", **fixture)
            assert any("Offline " + tag in note for note in local["notes"])
            # Conflict copies are deliberately published on the following native sync pass.
            self.worker("A", "tick")
            self.worker("B", "tick")
            received = self.worker("B", "observe", **fixture)
            assert received["project"] == "Server " + tag and received["drive"] == "Offline " + tag
            assert "Server " + tag in received["note"]
            assert any("Offline " + tag in note for note in received["notes"])
            return "Native Projekte, Notizen, Drive; Serveränderung; Offlineänderung; beide Konfliktfassungen erhalten."

        def vault():
            shared = dict(tag=tag, broker_root=str(Path.home() / ".local/share/lumen"))
            version = self.worker("A", "vault", mode="upload", **shared)
            self.worker("B", "vault", mode="download", **shared, **version)
            return "KDBX verschlüsselt übertragen, Datei-Hash verglichen und Tresor auf B geöffnet."

        def backup():
            self.worker("A", "backup", tag=tag)
            return "Backup erstellt, alle Blöcke geprüft und wiederhergestellten Inhalt exakt verglichen."

        def diagnostics():
            self.worker("A", "tick")
            batch = self.api.call(
                "/api/device-diagnostics",
                dict(request_id=str(uuid4()), devices=[self.config("A")["device_id"]]),
            )
            self.worker("A", "tick")
            result = self.api.call("/api/device-diagnostics/" + batch["id"])["actions"][0]
            assert result["state"] == "completed" and result["result"]["cpu"] == 12.5
            return "Echte Auftragszustände; ausdrücklich synthetische CPU/RAM-Werte."

        def permissions():
            config = self.config("A")
            path = "/api/devices/" + config["device_id"] + "/permissions"
            rights = self.bridge(config, "/bridge/me")["capabilities"]
            try:
                self.api.call(path, dict(capabilities=[r for r in rights if r != "drive"]), "PUT")
                try:
                    self.bridge(config, "/bridge/drive/inventory")
                except urllib.error.HTTPError as error:
                    assert error.code == 403
                else:
                    raise AssertionError("Entzogenes Recht blieb aktiv")
            finally:
                self.api.call(path, dict(capabilities=rights), "PUT")
            assert self.bridge(config, "/bridge/drive/inventory")
            return "Entzug wird sofort mit 403 wirksam; ursprüngliche Rechte wiederhergestellt."

        def data_access():
            config = self.config("A")
            path = "/api/devices/" + config["device_id"] + "/data-access"
            try:
                previous = self.api.call(path)
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                report["checks"].append(dict(name="Datenbereiche", status="UNAVAILABLE",
                    detail="Bereichsfreigaben noch nicht auf Staging ausgerollt."))
                return "Bestehende Installation unverändert."
            other = self.config("B")
            other_path = "/api/devices/" + other["device_id"] + "/data-access"
            other_before = self.api.call(other_path)
            try:
                selected = dict(areas=[a for a in previous["areas"] if a != "drive"], revision=previous["revision"])
                saved = self.api.call(path, selected, "PUT")
                assert self.api.call(path, selected, "PUT") == saved
                try:
                    self.bridge(config, "/bridge/drive/inventory")
                except urllib.error.HTTPError as error:
                    assert error.code == 403
                else:
                    raise AssertionError("Nicht freigegebener Datenbereich blieb erreichbar")
                assert self.api.call(other_path) == other_before
                assert self.bridge(other, "/bridge/drive/inventory")
                assert "backup" in self.bridge(config, "/bridge/me")["capabilities"]
            finally:
                current = self.api.call(path)
                self.api.call(path, dict(areas=previous["areas"], revision=current["revision"]), "PUT")
            return "Bereich nur für A entzogen; B unverändert; Wiederholung sicher; Backuprecht erhalten; Auswahl wiederhergestellt."

        def lifecycle():
            self.pair("lifecycle")
            config = self.config("lifecycle")
            path = "/api/devices/" + config["device_id"]
            supported = True
            try:
                self.api.call(path + "/disconnection")
            except urllib.error.HTTPError as error:
                if error.code != 404:
                    raise
                supported = False
            try:
                if supported:
                    self.worker("lifecycle", "disconnect")
                    result = self.api.call(path + "/disconnection")
                    assert result["revoked"] and result["backup"]["state"] == "undecided"
                    self.api.call(path + "/backup-disposition", {"decision": "retain"})
                    assert self.api.call(path + "/disconnection")["backup"]["state"] == "retain"
                else:
                    self.api.call(path, method="DELETE")
                try:
                    self.bridge(config, "/bridge/me")
                except urllib.error.HTTPError as error:
                    assert error.code == 401
                else:
                    raise AssertionError("Widerrufener Schlüssel blieb aktiv")
            finally:
                self.api.call(path, method="DELETE")
                connection = self.connection_path("lifecycle")
                if connection.exists():
                    connection.rename(connection.with_name("revoked-" + config["device_id"] + ".json"))
            report["checks"].append(
                dict(
                    name="Trennen / Orphan / Aufbewahren",
                    status="PASS" if supported else "UNAVAILABLE",
                    detail="Staging-Endpunkte geprüft."
                    if supported
                    else "Neue Lifecycle-Version noch nicht auf Staging ausgerollt.",
                )
            )
            return "Separates Testgerät widerrufen; alter Schlüssel bekommt 401."

        check("Projekte / Notizen / Drive / Offline-Konflikt", replication)
        check("Verschlüsselter Tresor A → B", vault)
        check("Restic Backup / Vollprüfung / Wiederherstellung", backup)
        check("Systemdiagnose", diagnostics)
        check("Geräterechte", permissions)
        check("Datenbereiche pro Gerät", data_access)
        check("Widerruf des Testgeräts", lifecycle)
        report["limits"] = (
            "Keine KDE-/Hardware-/Passkey-/KI-Abnahme. Nur synthetische Daten; Testdaten bleiben zur Prüfung erhalten."
        )
        save(self.root / "last-report.json", report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["setup", "status", "tick", "test", "gui"])
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--admin-file", type=Path)
    parser.add_argument("--profiles", nargs="+", choices=["A", "B"], default=["A", "B"])
    args = parser.parse_args()
    if args.command == "gui":
        from staging_desktop_window import show

        return show(args.state)
    sim = Simulator(args.state)
    with sim.locked():
        if args.command == "setup":
            result = sim.setup(args.admin_file)
        else:
            sim.login()
            if args.command == "status":
                result = sim.api.call("/api/devices")
                result = [
                    {k: row.get(k) for k in ("id", "name", "revoked", "last_seen", "last_backup")}
                    for row in result
                ]
            elif args.command == "tick":
                result = {slot: sim.worker(slot, "tick") for slot in args.profiles}
            else:
                result = sim.test()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "test" and any(r["status"] == "FAIL" for r in result["checks"]):
            return 1
        if args.command == "test" and any(r["status"] == "UNAVAILABLE" for r in result["checks"]):
            return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(
            type(error).__name__
            + ": "
            + (
                str(error)
                if isinstance(error, (ValueError, RuntimeError))
                else "Simulator fehlgeschlagen; kein Erfolg gemeldet."
            ),
            file=sys.stderr,
        )
        sys.exit(1)
