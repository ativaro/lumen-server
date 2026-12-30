"""Native approval for a server-initiated connection. No terminal and no inbound listener."""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
from uuid import UUID

from PySide6.QtCore import QEvent, QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QScrollArea,
    QWidget,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QMessageBox,
    QVBoxLayout,
)

import lumen_connect as client

desktop_files = Path(os.environ.get("LUMEN_DESKTOP_FILES", Path.home() / ".local/share/lumen/files"))
if Path(__file__).with_name("appearance.py").is_file():
    desktop_files = Path(__file__).parent
sys.path.insert(0, str(desktop_files))


t = client.t


def label(text, size=None):
    item = QLabel(text)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(True)
    if size:
        font = item.font()
        font.setPointSize(size)
        font.setBold(size >= 20)
        item.setFont(font)
    return item


class Worker(QThread):
    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = ""

    def run(self):
        try:
            self.result = self.operation()
        except client.Unverified:
            self.error = t(
                "Lumen Desktop kann das Zertifikat deines Servers nicht prüfen. Lade die Seite deines Servers neu und erstelle einen neuen Link. Hilft das nicht, aktualisiere Lumen Server. Prüfe auch Datum und Uhrzeit dieses Rechners.",
                "Lumen Desktop cannot verify your server’s certificate. Reload your server’s page and create a new link. If that does not help, update Lumen Server. Also check this computer’s date and time.",
            )
        except urllib.error.HTTPError as error:
            self.error = (
                t(
                    "Die Anfrage ist abgelaufen. Bitte im Server erneut starten.",
                    "This request expired. Please start again on the server.",
                )
                if error.code == 410
                else t("Der Server ist gerade nicht bereit. Versuche es gleich noch einmal.",
                       "The server is not ready right now. Try again in a moment.")
                if error.code >= 500
                else t("Der Server hat die Anfrage abgelehnt.", "The server rejected this request.")
            )
        except client.TooLarge:
            self.error = t(
                "Der Server hat geantwortet, aber die Antwort ist für dieses Fenster zu groß.",
                "The server answered, but the answer is too large for this window.",
            )
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            self.error = t(
                "Die Verbindung konnte nicht eingerichtet werden. Prüfe Serveradresse, Zertifikat und Netzwerk.",
                "Could not set up the connection. Check the server address, certificate and network.",
            )


def accept_pairing(uri, capabilities=None):
    client.ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (client.ROOT / "pairing.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if client.CONFIG.exists():
            raise ValueError("Eine vorhandene Verbindung wird nicht ersetzt.")
        config = client.pairing_request(uri, "approve", capabilities)
        # The person's own key of the conversation goes to a file of its own, never into `connection.json`.
        seat = client.take_seat(config)
        UUID(config["device_id"])
        if not all(
            isinstance(config.get(k), str) and 32 <= len(config[k]) <= 200 for k in ("token", "backup_token")
        ):
            raise ValueError("Ungültige Geräteantwort.")
        identity = client.request(config, "/bridge/me")
        if not isinstance(identity, dict) or identity.get("device_id") != config["device_id"]:
            raise ValueError("Gerätekennung stimmt nicht.")
        config["system_access"] = dict(
            server=config["server"],
            device_id=config["device_id"],
            version=2,
            enabled="system_read" in config.get("capabilities", []),
        )
        client.save_private(client.CONFIG, json.dumps(config))
        try:
            client.save_seat(config, seat)
        except OSError:
            pass  # Paired all the same: the conversation then sends with the device token and says so.
    sync_errors = []
    try:
        from sync_settings import prepare_connection
        config = prepare_connection()
    except (OSError, ValueError, RuntimeError, ImportError):
        sync_errors.append(t("Verbindungsprüfung", "Connection verification"))
    # Pairing grants access; publishing existing local data needs separate setup.
    try:
        service = subprocess.run(
            ["systemctl", "--user", "enable", "--now", "lumen-server-connector.service"],
            capture_output=True,
            timeout=20,
        )
        return {"watching": service.returncode == 0, "sync_errors": sync_errors}
    except (OSError, subprocess.SubprocessError):
        return {"watching": False, "sync_errors": sync_errors}


class PairingDialog(QDialog):
    def __init__(self, uri):
        super().__init__()
        self.uri = uri
        self.worker = None
        self.callback = None
        self.setWindowTitle(t("Lumen · Server verbinden", "Lumen · Connect server"))
        self.setWindowIcon(QIcon.fromTheme("lumen"))
        self.setMinimumSize(560, 550)
        self.resize(580, 550)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 28, 32, 28)
        outer.setSpacing(18)
        # What is to be read before allowing scrolls on a low screen; nothing is cut off and the buttons stay.
        self.body = QScrollArea()
        self.body.setWidgetResizable(True)
        self.body.setFrameShape(QFrame.NoFrame)
        self.body.viewport().setAutoFillBackground(False)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)
        self.body.setWidget(content)
        content.setAutoFillBackground(False)  # `setWidget` turns it on.
        outer.addWidget(self.body, 1)
        header = QHBoxLayout()
        icon = QLabel()
        fallback = (
            Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
            / "icons/hicolor/scalable/apps/lumen.svg"
        )
        icon.setPixmap(QIcon.fromTheme("lumen", QIcon(str(fallback))).pixmap(52, 52))
        header.addWidget(icon)
        header.addWidget(label("Lumen Desktop", 14), 1)
        root.addLayout(header)
        self.title = label(t("Dein Server möchte sich verbinden.", "Your server wants to connect."), 23)
        root.addWidget(self.title)
        self.description = label(
            t(
                "Prüfe Adresse und Konto, bevor du die Verbindung erlaubst.",
                "Check the address and account before you allow the connection.",
            )
        )
        root.addWidget(self.description)
        card = QFrame()
        card.setObjectName("serverIdentity")
        card.setStyleSheet(
            "QFrame#serverIdentity { border: 1px solid palette(mid); border-radius: 14px; background: palette(base); }"
        )
        fields = QVBoxLayout(card)
        fields.setContentsMargins(18, 16, 18, 16)
        fields.setSpacing(8)
        self.server = label("", 11)
        self.trust = label("")  # What counts before allowing, under the address.
        self.own_certificate = label(t(
            "Dein Server hat sein Zertifikat selbst ausgestellt. Lumen Desktop vertraut ihm für diese Verbindung. Die KI-Engine auf diesem Rechner vertraut ihm, solange die Verbindung besteht, auch bei anderen Adressen.",
            "Your server issued its certificate itself. Lumen Desktop trusts it for this connection. The AI engine on this computer trusts it for other addresses too, for as long as the connection exists.",
        ))
        self.own_certificate.hide()
        self.account = label(t("Anfrage wird geprüft …", "Checking request …"), 10)
        self.account.setMinimumHeight(self.account.fontMetrics().lineSpacing() * 3 + 8)
        fields.addWidget(self.server)
        fields.addWidget(self.trust)
        fields.addWidget(self.own_certificate)
        fields.addWidget(self.account)
        root.addWidget(card)
        self.permissions = label(
            t(
                "Die Verbindung gleicht bestätigte Server-Erinnerungen ab und zeigt neue Berichte. Sie ermöglicht Serveraufträge und ein verschlüsseltes Sicherungsziel. Lokale Dateien werden dadurch nicht hochgeladen; Desktop-Aufträge werden nicht automatisch ausgeführt.",
                "This connection syncs approved server memories and shows new reports. It enables server tasks and an encrypted backup destination. Local files are not uploaded by pairing; desktop tasks are not executed automatically.",
            )
        )
        root.addWidget(self.permissions)
        self.rights_scroll = QScrollArea()
        self.rights_scroll.setWidgetResizable(True)
        self.rights_scroll.setMinimumHeight(170)
        self.rights_scroll.setMaximumHeight(260)
        choices = QWidget()
        self.rights_layout = QVBoxLayout(choices)
        self.rights_scroll.setWidget(choices)
        root.addWidget(self.rights_scroll)
        self.rights_scroll.hide()
        self.rights_checks = {}
        self.status = label("")
        self.status.setAccessibleName(t("Verbindungsstatus", "Connection status"))
        root.addStretch()
        row = QHBoxLayout()
        self.decline = QPushButton(t("Ablehnen", "Decline"))
        self.decline.setObjectName("quiet")
        self.decline.setAutoDefault(False)
        self.approve = QPushButton(t("Verbindung erlauben", "Allow connection"))
        self.approve.setStyleSheet(
            "QPushButton { background: palette(highlight); color: palette(highlighted-text); border: none; padding: 10px 20px; } QPushButton:disabled { background: palette(button); color: palette(text); }"
        )
        self.approve.setAutoDefault(False)
        self.approve.setEnabled(False)
        row.addWidget(self.decline)
        row.addStretch()
        row.addWidget(self.approve)
        outer.addWidget(self.status)
        outer.addLayout(row)
        self.decline.clicked.connect(self.reject_request)
        self.approve.clicked.connect(self.confirm)
        try:
            config, _ = client.parse_pairing_uri(uri)
            self.server.setText(config["server"])
            if client.CONFIG.exists():
                self.status.setText(
                    t(
                        "Dieser Desktop ist bereits verbunden. Die vorhandene Verbindung bleibt erhalten. Zum neu Verbinden zuerst in Lumen Desktop die Verbindung trennen und dann einen neuen Link erstellen.",
                        "This desktop is already paired. Its existing connection will be preserved. To connect again, first disconnect in Lumen Desktop, then create a new link.",
                    )
                )
                self.account.setText("")
            else:
                self.trust.setText(t(
                    "Erlaube die Verbindung nur, wenn du den Link gerade selbst auf deinem Server erstellt hast.",
                    "Only allow this connection if you have just created the link yourself on your server.",
                ))
                QTimer.singleShot(
                    0, lambda: self.run_job(lambda: client.pairing_request(uri, "preview"), self.preview)
                )
        except ValueError:
            self.account.setText("")
            self.status.setText(
                t(
                    "Ungültige Anfrage. Bitte die Verbindung im Server starten.",
                    "Invalid request. Please start the connection on the server.",
                )
            )

    def run_job(self, operation, callback):
        self.callback = callback
        self.approve.setEnabled(False)
        self.decline.setEnabled(False)
        self.worker = Worker(operation, self)
        self.worker.finished.connect(self.finished_job)
        self.worker.start()

    def finished_job(self):
        self.decline.setEnabled(True)
        if self.worker.error:
            self.status.setText(self.worker.error)
            if not self.rights_checks:  # Nothing was checked, and nothing is being checked any more.
                self.account.setText("")
                self.grow()
        else:
            self.callback(self.worker.result)

    def grow(self):
        """To what the window shows, as far as the screen allows."""
        self.layout().activate()  # A status just set takes its height from the view first.
        missing = self.body.widget().layout().totalHeightForWidth(self.body.viewport().width()) - self.body.viewport().height()
        self.resize(self.width(), min(self.height() + max(0, missing), self.screen().availableGeometry().height() - 40))

    def preview(self, data):
        self.can_choose_rights = "capabilities_v1" in data.get("pairing_features", [])
        self.account.setText(data["account"] + "\n" + data["email"] + "\n" + data["name"])
        self.own_certificate.setVisible(bool(data.get("ca_file")))
        rights = {
            "backup": t("Verschlüsselte Sicherungen", "Encrypted backups"),
            "tasks": t("Serveraufträge", "Server tasks"),
            "artifacts": t("Ergebnisdateien", "Result files"),
            "memory": t("Bestätigtes Gedächtnis", "Approved memory"),
            "memory_sync": t("Persönliches Gedächtnis synchronisieren", "Synchronize personal memory"),
            "notifications": t("Benachrichtigungen", "Notifications"),
            "desktop": t("Desktop-Übergaben", "Desktop handoffs"),
            "system_read": t(
                "Systemstatus und Geräteinformationen ohne weitere Rückfragen",
                "System status and device information without further prompts",
            ),
            "projects": t("Serverprojekte nutzen", "Use server projects"),
            "preferences_sync": t("Persönliche Einstellungen synchronisieren", "Synchronize personal preferences"),
            "drive": t("Lumen Drive synchronisieren", "Synchronize Lumen Drive"),
            "notes": t("Lumen Notes verwenden", "Use Lumen Notes"),
            "code": t("Lumen Code verwenden", "Use Lumen Code"),
            "media": t("Lumen Audio Studio verwenden", "Use Lumen Audio Studio"),
            "translate": t("Lumen Compose verwenden", "Use Lumen Compose"),
            "approvals": t("Serveränderungen am Desktop erlauben", "Allow server changes on desktop"),
            "device_control": t("Andere Servergeräte von diesem Desktop verwalten", "Manage other server devices from this desktop"),
            "manage": t("Lumen-Dienste und Updates verwalten", "Manage Lumen services and updates"),
            "wake": t("Geräte im lokalen Netzwerk aufwecken", "Wake devices on the local network"),
            "vault_sync": t("Lumen Vault verwenden", "Use Lumen Vault"),
            "services": t("Freigegebene Dienstzugänge", "Delegated service access"),
            "inbox": t("Mailkonten lesen und Entwürfe vorschlagen", "Read mail and propose drafts"),
            "chat": t("Lumen Chat & Meet verwenden", "Use Lumen Chat & Meet"),
            "household": t("Haushaltseinträge lesen und bearbeiten", "Read and edit household entries"),
        }
        selected = data.get(
            "capabilities",
            [
                key
                for key in rights
                if key
                not in (
                    "services",
                    "inbox",
                    "household",
                    "notes",
                    "projects",
                    "drive",
                    "vault_sync",
                    "wake",
                    "manage",
                    "device_control",
                    "approvals",
                )
            ],
        )
        self.permissions.setText(t(
            "Wähle die erlaubten Serverfunktionen. Deine lokalen Daten bleiben erhalten. Den Datenabgleich richtest du danach ausdrücklich unter Einstellungen → Verbindungen und Geräte → Lokaler Datenabgleich ein. Chat & Meet, Notes, Projekte, Code, Audio Studio, Vault und Inbox verwendest du direkt auf dem Server. Die Kopplung lädt keine lokalen Erinnerungen hoch. KI-Freigaben bleiben getrennt.",
            "Choose the allowed server features. Your local data is preserved. Set up data sync explicitly afterwards under Settings → Connections and devices → Local data sync. Chat & Meet, Notes, Projects, Code, Audio Studio, Vault and Inbox run directly on the server. Pairing does not upload local memories. AI permissions remain separate."))
        for key in selected:
            if key not in rights:
                continue
            check = QCheckBox(rights[key].replace("&", "&&"))
            check.setChecked(key != "preferences_sync")
            check.setEnabled(self.can_choose_rights)
            self.rights_checks[key] = check
            self.rights_layout.addWidget(check)
        self.rights_scroll.show()
        if not self.can_choose_rights:
            self.status.setText(t("Dieser Server unterstützt die Auswahl nur im Browser. Zum Abwählen dort eine neue Anfrage erstellen.", "This server supports selection only in the browser. Create a new request there to deselect features."))
        self.approve.setEnabled(data.get("protocol", 1) == 1)
        self.decline.setFocus()
        self.grow()  # The choices are taller than the first view.

    def confirm(self):
        self.status.setText(t("Verbindung wird eingerichtet …", "Setting up the connection …"))
        rights = [key for key, check in self.rights_checks.items() if check.isChecked()] if self.can_choose_rights else None
        self.rights_scroll.setEnabled(False)
        self.run_job(lambda: accept_pairing(self.uri, rights), self.connected)

    def connected(self, data):
        self.title.setText(t("Dein Desktop ist verbunden.", "Your desktop is connected."))
        self.status.setText(
            t("Die Server-Apps sind verbunden. Einen zusätzlichen Abgleich lokaler Daten richtest du unter Einstellungen → Verbindungen und Geräte → Lokaler Datenabgleich ein.", "Your server apps are connected. Configure any additional local data sync under Settings → Connections and devices → Local data sync.")
            if data["watching"]
            else t(
                "Verbunden. Der Hintergrunddienst konnte nicht gestartet werden.",
                "Connected. The background service could not be started.",
            )
        )
        if data.get("sync_errors"):
            self.status.setText(t("Verbunden. Prüfung unter Einstellungen → Verbindungen und Geräte → Lokaler Datenabgleich erforderlich: ", "Connected. Review Settings → Connections and devices → Local data sync: ") + ", ".join(data["sync_errors"]))
        self.rights_scroll.hide()
        self.approve.clicked.disconnect()
        self.approve.setText(t("Abgleich einrichten", "Set up synchronization"))
        self.approve.setEnabled(True)
        self.approve.clicked.connect(self.open_sync_settings)
        self.decline.setText(t("Fertig", "Done"))
        self.decline.clicked.disconnect()
        self.decline.clicked.connect(self.accept)

    def open_sync_settings(self):
        open_sync_settings(self.status)

    def reject_request(self):
        if self.approve.isEnabled():
            self.run_job(lambda: client.pairing_request(self.uri, "decline"), lambda _: self.reject())
        else:
            self.reject()

    def reject(self):
        if not self.worker or not self.worker.isRunning():
            super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)


def drafts_go():
    return t("Nicht gesendete Nachrichten und Entwürfe aus Chat & Meet auf diesem Desktop werden dabei gelöscht.",
             "Unsent messages and drafts from Chat & Meet on this desktop are deleted.")


class ArtifactDialog(QDialog):
    def __init__(self, identity):
        super().__init__()
        self.identity = str(UUID(identity))
        self.config = client.read_config()
        self.worker = None
        self.action = None
        self._receive_generation = 0
        self._receive_active = self._receive_waiting = self._receive_closing = False
        self._receive_operation = None
        self.finished.connect(self._receive_finished)
        self.setWindowTitle(t("Lumen · Datei vom Server", "Lumen · File from server"))
        self.resize(520, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        from desktop_design import AppHeader
        header = AppHeader(t("Auf diesem Desktop öffnen?", "Open on this desktop?"), parent=self)
        self.heading = header.title
        layout.addWidget(header)
        self.details = label(self.config["server"])
        layout.addWidget(self.details)
        self.notice = label(
            t(
                "Eine geprüfte Kopie wird lokal geöffnet. Deine Dateien bleiben erhalten.",
                "A verified copy will be opened locally. Your existing files are preserved.",
            )
        )
        layout.addWidget(self.notice)
        self.status = label(t("Anfrage wird geprüft …", "Checking request …"))
        layout.addWidget(self.status)
        controls = QHBoxLayout()
        self.decline = QPushButton(t("Ablehnen", "Decline"))
        self.open = QPushButton(t("Erlauben", "Allow"))
        self.open.setEnabled(False)
        controls.addWidget(self.decline)
        controls.addStretch()
        controls.addWidget(self.open)
        layout.addLayout(controls)
        self.decline.clicked.connect(self.declined)
        self.open.clicked.connect(self.accepted_request)
        self.work(lambda: client.request(self.config, "/bridge/actions/" + self.identity), self.preview)

    def work(self, operation, callback):
        self.open.setEnabled(False)
        self.decline.setEnabled(False)
        self.worker = Worker(operation, self)

        def done():
            self.decline.setEnabled(True)
            if self.worker.error:
                self.status.setText(self.worker.error)
            else:
                callback(self.worker.result)

        self.worker.finished.connect(done)
        self.worker.start()

    def preview(self, action):
        self.action = action
        self.details.setText(
            action["name"] + " · " + str(action["size"]) + " Bytes\n" + self.config["server"]
        )
        self.status.setText(t("Du erlaubst nur das Öffnen dieser Datei.", "You only allow this file to open."))
        self.open.setEnabled(action["state"] == "pending")

    def accepted_request(self):
        if self._receive_active or not self.action or self.action.get("state") != "pending":
            return
        self._receive_active = True
        self._receive_generation += 1
        self.open.setEnabled(False)
        self.decline.setEnabled(False)
        self.decline.setText(t("Schließen", "Close"))
        self.status.setText(t("Datei wird geprüft …", "Verifying file …"))
        try:
            from interop_dialogs import run_job
            config, action = dict(self.config), dict(self.action)
            self._receive_operation = dict(
                generation=self._receive_generation, identity=self.identity, revision=action["revision"],
                config=config, details=self.details.text(), inputs=self._receive_inputs(config),
            )
            self._receive_waiting = True
            try:
                result = run_job(
                    self, t("Lumen · Datei empfangen", "Lumen · Receive file"),
                    lambda job: client.receive_artifact(config, action, job=job),
                )
            finally:
                self._receive_waiting = False
            if result is None:
                self._receive_notice(t("Empfang abgebrochen. Eine neue Anfrage kannst du im Server senden.",
                                       "Reception cancelled. You can send a new request on the server."))
            else:
                self.opened(result)
        except Exception:
            self._receive_notice(t("Empfang nicht bestätigt. Prüfe die Anfrage im Server; es wird nichts erneut geöffnet.",
                                   "Reception not confirmed. Check the request on the server; nothing will be reopened."))
        finally:
            if self._receive_closing:
                QDialog.reject(self)

    @staticmethod
    def _receive_file(path, limit):
        import hashlib
        import stat
        def identity(info):
            return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
        path = Path(path)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
                raise ValueError("Connection file is not a bounded regular file")
            data = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        if len(data) > limit or identity(before) != identity(after) or identity(after) != identity(path.stat()):
            raise ValueError("Connection file changed")
        return (str(path), identity(after), hashlib.sha256(data).hexdigest()), data

    def _receive_inputs(self, config):
        # The service alone reads the pairing; the file's identity around the read shows a change meanwhile.
        def identity():
            info = os.lstat(client.CONFIG)
            return (str(client.CONFIG), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)
        stamp = identity()
        current = client.read_config()
        if current != config or identity() != stamp:
            raise ValueError("Connection changed")
        ca = self._receive_file(current["ca_file"], 1024 * 1024)[0] if current.get("ca_file") else None
        return client.connection_scope(current), stamp, ca

    def _receive_current(self, operation):
        try:
            return bool(
                operation and self._receive_operation is operation and not self._receive_closing
                and self.isVisible() and self._receive_generation == operation["generation"]
                and self.identity == operation["identity"] and self.action["id"] == operation["identity"]
                and self.action["revision"] == operation["revision"] and self.config == operation["config"]
                and self.details.text() == operation["details"]
                and self._receive_inputs(operation["config"]) == operation["inputs"]
            )
        except Exception:
            return False

    def _receive_notice(self, message):
        if not self._receive_closing:
            self.status.setText(message)
            self.open.setEnabled(False)
            self.decline.setEnabled(True)

    def _receive_finished(self, result):
        if self._receive_active:
            self._receive_closing = True
            self._receive_generation += 1

    def opened(self, result):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        operation = self._receive_operation
        try:
            if not self._receive_current(operation):
                raise ValueError("Reception no longer current")
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(result["path"]))
            if not self._receive_current(operation):
                raise ValueError("Reception changed during URL dispatch")
            self.work(
                lambda: client.request(
                    operation["config"], "/bridge/actions/" + operation["identity"],
                    dict(state="completed" if opened else "failed", revision=result["revision"]),
                ),
                lambda _: self.accept(),
            )
        except Exception:
            self._receive_notice(t("Anfrage oder Verbindung geändert. Die Datei wird nicht erneut geöffnet.",
                                   "Request or connection changed. The file will not be reopened."))

    def declined(self):
        if self._receive_active:
            self.reject()
            return
        if self.action and self.action["state"] == "pending":
            self.work(
                lambda: client.request(
                    self.config,
                    "/bridge/actions/" + self.identity,
                    dict(state="declined", revision=self.action["revision"]),
                ),
                lambda _: self.reject(),
            )
        else:
            self.reject()

    def reject(self):
        if self._receive_active:
            self._receive_closing = True
            self._receive_generation += 1
            if self._receive_waiting:
                return
        if not self.worker or not self.worker.isRunning():
            super().reject()

    def closeEvent(self, event):
        if self._receive_active:
            self._receive_closing = True
            self._receive_generation += 1
            if self._receive_waiting:
                event.ignore()
                return
        if self.worker and self.worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)


class LaunchDialog(ArtifactDialog):
    def __init__(self, identity):
        super().__init__(identity)
        self.setWindowTitle(t("Lumen · App auf diesem Desktop", "Lumen · App on this desktop"))
        self.heading.setText(t("App hier öffnen?", "Open app here?"))
        self.notice.setText(t("Du erlaubst den Start auf diesem Gerät.", "You allow the app to start on this device."))

    def preview(self, action):
        self.action = action
        names = {"companion": "Lumen Companion", "system": "Lumen System"}
        if action.get("app") not in names:
            self.status.setText(t("Diese App ist nicht freigegeben.", "This app is not allowed."))
            return
        self.details.setText(names[action["app"]] + "\n" + self.config["server"])
        self.status.setText(
            t(
                "Nur die App wird geöffnet. Das Fenster wählst du selbst. Companion verarbeitet ein Bild erst, wenn du es in der Vorschau erlaubst.",
                "Only the app opens. You choose the window. Companion processes an image only after you allow it in the preview.",
            )
        )
        self.open.setEnabled(action["state"] == "pending")

    def accepted_request(self):
        def claim():
            result = client.request(
                self.config,
                "/bridge/actions/" + self.identity,
                dict(state="claimed", revision=self.action["revision"]),
            )
            if result.get("replayed"):
                return result
            current = client.request(self.config, "/bridge/actions/" + self.identity)
            if current["state"] != "claimed" or current["revision"] != result["revision"]:
                raise ValueError("Request no longer valid")
            return result

        self.work(claim, self.launch)

    def launch(self, result):
        if result.get("replayed"):
            self.status.setText(
                t("Diese Anfrage wurde bereits ausgeführt.", "This request was already handled.")
            )
            return
        paths = {"companion": "screen_companion.py", "system": "system_app.py"}
        path = desktop_files / paths[self.action["app"]]
        try:
            if not path.is_file():
                raise OSError("Unavailable")
            subprocess.Popen(
                [sys.executable, str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self.status.setText(
                t(
                    "Diese App ist auf dem Desktop noch nicht installiert.",
                    "This app is not installed on the desktop yet.",
                )
            )
            state = "failed"
        else:
            state = "completed"
        self.work(
            lambda: client.request(
                self.config,
                "/bridge/actions/" + self.identity,
                dict(state=state, revision=result["revision"]),
            ),
            lambda _: self.accept() if state == "completed" else None,
        )


class SnapshotDialog(LaunchDialog):
    """Only the bounded measurements shown here leave the desktop after confirmation."""

    def __init__(self, identity):
        super().__init__(identity)
        self.setWindowTitle(t("Lumen · Systemstatus teilen", "Lumen · Share system status"))
        self.heading.setText(t("Diesen Systemstatus teilen?", "Share this system snapshot?"))
        self.notice.setText(
            t(
                "Nur diese Werte gehen an deinen Server. Keine Prozessnamen, Fenster, Dateien oder laufende Überwachung.",
                "Only these readings go to your server. No process names, windows, files or ongoing monitoring.",
            )
        )
        self.snapshot = None

    def preview(self, action):
        self.action = action
        if action.get("app") != "system_snapshot" or action.get("state") != "pending":
            self.status.setText(t("Diese Anfrage ist nicht mehr gültig.", "This request is no longer valid."))
            return
        self.details.setText(self.config["server"])
        self.status.setText(t("Lokale Vorschau wird gemessen …", "Measuring local preview …"))
        self.work(system_snapshot, self.measured)

    def measured(self, value):
        self.snapshot = value

        def gib(number):
            return "—" if number is None else f"{number / 1024**3:.1f} GiB"

        def rate(number):
            return "—" if number is None else f"{number / 1024:.1f} KiB/s"

        self.details.setText(
            self.config["server"]
            + "\n\n"
            + f"CPU: {value['cpu'] if value['cpu'] is not None else '—'} % · {value['cores']} "
            + t("Kerne", "cores")
            + "\n"
            + f"RAM: {gib(value['memory_used'])} / {gib(value['memory_total'])}\n"
            + t("Laufwerk", "Disk")
            + f": {gib(value['disk_used'])} / {gib(value['disk_total'])}\n"
            + t("Netzwerk", "Network")
            + f": ↓ {rate(value['receive'])} ↑ {rate(value['send'])}"
        )
        self.status.setText(
            t(
                "Du erlaubst das einmalige Senden dieser Werte.",
                "You allow Lumen to send these readings once.",
            )
        )
        # The measurements arrive after the dialog has been laid out.
        self.layout().invalidate()
        self.setMinimumHeight(self.layout().totalHeightForWidth(self.width()))
        self.open.setEnabled(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.snapshot and event.size().width() != event.oldSize().width():
            self.setMinimumHeight(self.layout().totalHeightForWidth(self.width()))

    def launch(self, claimed):
        if claimed.get("replayed") or not self.snapshot:
            self.status.setText(
                t("Diese Anfrage wurde bereits übernommen.", "This request was already claimed.")
            )
            return
        self.work(
            lambda: client.request(
                self.config,
                "/bridge/actions/" + self.identity,
                dict(state="completed", revision=claimed["revision"], result=self.snapshot),
            ),
            lambda _: self.accept(),
        )


def system_snapshot():
    return client.system_snapshot()


class HandoffDialog(QDialog):
    """A bounded text task; local tools and implicit desktop memory stay disabled."""

    def __init__(self, identity):
        super().__init__()
        from PySide6.QtWidgets import QPlainTextEdit

        self.identity = str(UUID(identity))
        self.config = client.read_config()
        self.worker = self.backend = None
        self.task = None
        self.running = False
        self.pending_result = None
        self.setWindowTitle(t("Lumen · Auftrag übernehmen", "Lumen · Continue task"))
        self.resize(600, 540)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addWidget(label(t("Hier weiterarbeiten", "Continue here"), 22))
        layout.addWidget(label(self.config["server"]))
        self.content = QPlainTextEdit()
        self.content.setReadOnly(True)
        self.content.setAccessibleName(
            t("Auftrag und bestätigter Zwischenstand", "Task and approved checkpoint")
        )
        layout.addWidget(self.content, 1)
        layout.addWidget(
            label(
                t(
                    "Nur dieser Auftrag und sein ausdrücklich freigegebener Kontext werden verarbeitet. Keine lokalen Dateien oder Werkzeuge. Das Ergebnis geht zurück an deinen Server.",
                    "Only this task and its explicitly shared context will be processed. No local files or tools. The result returns to your server.",
                )
            )
        )
        self.status = label(t("Anfrage wird geprüft …", "Checking request …"))
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.close_button = QPushButton(t("Schließen", "Close"))
        self.start_button = QPushButton(t("Auf diesem Desktop fortsetzen", "Continue on this desktop"))
        self.start_button.setEnabled(False)
        row.addWidget(self.close_button)
        row.addStretch()
        row.addWidget(self.start_button)
        layout.addLayout(row)
        self.close_button.clicked.connect(self.stop_or_close)
        self.start_button.clicked.connect(self.claim)
        self.lease = QTimer(self)
        self.lease.setInterval(15000)
        self.lease.timeout.connect(self.renew)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.lost)
        self.work("/handoff", None, self.preview)

    def work(self, suffix, body, callback):
        if self.worker and self.worker.isRunning():
            return False
        self.worker = Worker(
            lambda: client.request(self.config, "/bridge/tasks/" + self.identity + suffix, body), self
        )
        worker = self.worker

        def done():
            if worker.error:
                self.lost()
                self.status.setText(worker.error)
            else:
                callback(worker.result)
            if self.pending_result is not None:
                QTimer.singleShot(0, self.deliver)

        worker.finished.connect(done)
        worker.start()
        return True

    def preview(self, task):
        self.task = task
        self.content.setPlainText(task["prompt"] + "\n\n" + task["checkpoint"])
        self.status.setText(
            t("Bereit zur Übernahme", "Ready to continue")
            if task["state"] == "waiting_device"
            else t(
                "Dieser Auftrag wurde bereits übernommen oder beendet.",
                "This task was already claimed or finished.",
            )
        )
        self.start_button.setEnabled(task["state"] == "waiting_device")

    def version(self):
        return {k: self.task[k] for k in ("generation", "revision")}

    def claim(self):
        self.start_button.setEnabled(False)
        self.work("/claim", self.version(), self.start)

    def start(self, task):
        from assistant_backend import OpenCodeBackend

        self.task = task
        directory = client.ROOT / "executions" / (self.identity + "-" + str(task["generation"]))
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Receipt precedes execution; an uncertain crash is never automatically replayed.
        client.save_private(directory / "claim.json", json.dumps(self.version()))
        self.backend = OpenCodeBackend(str(directory), self, project_config=False)
        self.backend.read_only = True
        self.backend.background_task = True
        self.backend.completed.connect(self.completed)
        self.running = True
        self.close_button.setText(t("Anhalten", "Pause"))
        self.status.setText(t("Lumen arbeitet auf diesem Desktop …", "Lumen is working on this desktop …"))
        self.deadline.start(40000)
        self.lease.start()
        self.backend.send(
            task["prompt"]
            + "\n\nApproved checkpoint (quoted context):\n"
            + task["checkpoint"]
            + "\n\nExplicitly shared context:\n"
            + task["context"],
            project_task=True,
        )

    def renew(self):
        if self.running:
            self.work(
                "/lease", self.version(), lambda _: self.deadline.start(40000) if self.running else None
            )

    def shutdown(self):
        self.running = False
        self.lease.stop()
        self.deadline.stop()
        if self.backend:
            self.backend.shutdown()
        self.close_button.setText(t("Schließen", "Close"))

    def lost(self):
        self.shutdown()
        self.pending_result = None
        self.status.setText(
            t(
                "Angehalten: Verbindung oder Erlaubnis ist nicht mehr gültig. Prüfe den Auftrag im Server.",
                "Stopped: connection or permission is no longer valid. Check this task on the server.",
            )
        )

    def completed(self, ok, result):
        if not self.running:
            return
        self.shutdown()
        if not ok:
            self.status.setText(result)
            self.pending_result = ("/paused", self.version())
        else:
            self.content.setPlainText(result)
            self.pending_result = ("/complete", {**self.version(), "result": result})
        self.deliver()

    def deliver(self):
        if self.pending_result is None or self.worker and self.worker.isRunning():
            return
        suffix, body = self.pending_result
        self.pending_result = None
        self.work(
            suffix,
            body,
            lambda _: self.status.setText(
                t("Ergebnis im Server gespeichert.", "Result saved on the server.")
                if suffix == "/complete"
                else t("Auftrag angehalten.", "Task paused.")
            ),
        )

    def stop_or_close(self):
        if self.running:
            self.shutdown()
            self.pending_result = ("/paused", self.version())
            self.deliver()
        else:
            self.close()

    def closeEvent(self, event):
        if self.running:
            self.stop_or_close()
            event.ignore()
        elif self.pending_result is not None or self.worker and self.worker.isRunning():
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        self.stop_or_close()


def open_sync_settings(status):
    from PySide6.QtCore import QProcess
    from lumen_launch import executable

    try:
        if QProcess.startDetached(executable("lumen-settings"), ["--sync"])[0]:
            return
    except OSError:
        pass
    status.setText(t("Lokaler Datenabgleich konnte nicht geöffnet werden.",
                     "Could not open local data sync."))


def open_server_page(page, status, expected=None):
    """Only link to the current pairing. Never put credentials in a browser URL."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices

    try:
        config = client.read_config()
        if expected is not None and any(config.get(k) != expected.get(k) for k in ("server", "device_id", "token")):
            raise ValueError
        path = {"home": "", "account": "/?app=settings&section=general",
                "connections": "/?app=settings&section=connections",
                "provider": "/?app=settings&section=provider",
                "usage": "/?app=settings&section=provider#tokenverbrauch",
                "extensions": "/?app=settings&section=extensions",
                "notifications": "/?app=settings&section=notifications",
                "backups": "/?app=backups", "devices": "/?app=devices"}[page]
        if page == "devices":
            path += "&device=" + str(UUID(config["device_id"]))
        if QDesktopServices.openUrl(QUrl(config["server"] + path)):
            return
    except (OSError, KeyError, ValueError):
        pass
    status.setText(t("Browserziel nicht geöffnet. Prüfe die Serververbindung.",
                     "Could not open the browser page. Check the server connection."))


class ConnectionDialog(QDialog):
    """Direct entry from Drive, the app dialogs and --status."""

    reactivated = Signal()

    def __init__(self, parent=None, *, app_binding=None):
        super().__init__(parent)
        from desktop_design import AppHeader, PAGE_MARGIN, PAGE_SPACING
        from window_geometry import fit

        self._first_activation = True
        self.setWindowTitle(t("Lumen · Serververbindung", "Lumen · Server connection"))
        fit(self, (600, 440) if app_binding else (960, 780))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN, PAGE_MARGIN)
        layout.setSpacing(PAGE_SPACING)
        layout.addWidget(AppHeader(t("Serververbindung", "Server connection")))
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.NoFrame)
        if app_binding:
            self.panel = ConnectionIdentity(self)
            self.panel.status.setText(parent.windowTitle())
            self.panel.identity.setText(f"{app_binding.origin} · {app_binding.device}")
            self.panel.set_role(loading=True)
            self.panel.layout().addStretch()
        else:
            self.panel = ConnectionPanel(self)
        area.setWidget(self.panel)
        layout.addWidget(area)
        close = QPushButton(t("Schließen", "Close"))
        close.clicked.connect(self.reject)
        layout.addWidget(close, 0, Qt.AlignRight)
        if not app_binding:
            self.panel.refresh()

    def event(self, event):
        if event.type() == QEvent.WindowActivate:
            # Showing the dialog already starts a read.
            if not self._first_activation:
                self.reactivated.emit()
            self._first_activation = False
        return super().event(event)

    def reject(self):
        if not self.panel.busy():
            super().reject()

    def closeEvent(self, event):
        if self.panel.busy():
            event.ignore()
        else:
            super().closeEvent(event)


class ConnectionIdentity(QWidget):
    """The app dialog only shows this part. It never reads or changes device grants."""

    def __init__(self, parent):
        super().__init__(parent)
        self.worker = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.status = label("")
        self.status.setObjectName("settingsSectionTitle")
        layout.addWidget(self.status)
        self.identity = label("")
        self.identity.setObjectName("settingsDescription")
        layout.addWidget(self.identity)
        self.status.setAccessibleName(t("Verbindungsstatus", "Connection status"))
        layout.addSpacing(8)  # A group heading gets the page spacing above it, as in the Panorama reference.
        self.role_title = label(t("Rolle auf diesem Server", "Role on this server"))
        self.role_title.setObjectName("settingsSectionTitle")
        layout.addWidget(self.role_title)
        self.role = label("")
        layout.addWidget(self.role)
        self.grants = label(t("Auf diesem Gerät gelten deine Gerätefreigaben.",
                              "Your device permissions apply on this device."))
        self.grants.setObjectName("settingsDescription")
        layout.addWidget(self.grants)
        self.account = QPushButton(t("Konto im Browser öffnen", "Open account in browser"))
        self.account.setAutoDefault(False)
        layout.addWidget(self.account, 0, Qt.AlignLeft)
        self.account_hint = label(t("Prüfe im Browser Name und Server. Dort kann ein anderes Konto angemeldet sein.",
                                    "Check your name and server in the browser. A different account may be signed in."))
        self.account_hint.setObjectName("settingsDescription")
        layout.addWidget(self.account_hint)

    def set_role(self, role=None, *, loading=False, connected=True):
        if loading:
            text = t("Wird geladen …", "Loading …")
        elif role == "admin":
            text = t("Verwalter · Personen und Rollen verwaltest du im Web.",
                     "Administrator · Manage people and roles on the web.")
        elif role == "member":
            text = t("Mitglied · Du kannst eigene und für dich freigegebene Inhalte nutzen.",
                     "Member · You can use your own content and content shared with you.")
        else:
            text = t("Rolle unbekannt", "Role unknown")
        self.role.setText(text)
        self.role.setAccessibleName(self.role_title.text() + " · " + text)
        self.grants.setVisible(connected)
        for widget in (self.account, self.account_hint):
            widget.setVisible(connected and not loading and role is None)

    def busy(self):
        return self.worker is not None and self.worker.isRunning()


class ConnectionPanel(ConnectionIdentity):
    """The same connection controls in settings and in the direct status window."""

    def __init__(self, parent, show_sync=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QComboBox, QMenu, QTabWidget
        from desktop_design import PAGE_MARGIN, PAGE_SPACING

        self.config = None
        self.choosers = set()
        self.embedded = show_sync is not None
        self.account.clicked.connect(lambda: self.open_browser("account"))
        self.set_role(connected=False)
        layout = self.layout()
        layout.addSpacing(8)
        heading = label(t("Auf diesem Rechner", "On this computer"))
        heading.setObjectName("settingsSectionTitle")
        layout.addWidget(heading)
        self.programs = self.local_action(layout, "program_dialog.py", t("Programme für Lumen", "Programs for Lumen"),
            t("Eintragen oder entfernen. Danach im Web verbinden.", "Add or remove. Then connect on the web."), self.open_programs)
        self.computer = self.local_action(layout, "computer_dialog.py", t("Befehle auf diesem Rechner", "Commands on this computer"),
            t("Befehle, Dateiübertragungen und KI-Modell erlauben oder stoppen", "Allow or stop commands, file transfers and the AI model"), self.open_computer)
        self.system_access_button = QCheckBox(t("Automatische Systemabfragen", "Automatic system queries"))
        self.system_access_button.clicked.connect(self.change_system_access)
        layout.addWidget(self.system_access_button)
        hint = label(t("Standardmäßig aktiv. Teilt Systemstatus und Geräteinformationen mit deinem Server. Jederzeit abschaltbar.",
                       "Enabled by default. Shares system status and device information with your server. Turn off at any time."))
        hint.setObjectName("settingsDescription")
        layout.addWidget(hint)
        from settings_navigation import SectionButton
        if self.embedded or (desktop_files / "sync_overview.py").is_file():
            self.sync_button = SectionButton(t("Lokaler Datenabgleich", "Local data sync"),
                t("Gedächtnis, persönliche Einstellungen und Drive-Ordner", "Memory, personal settings and Drive folders"), compact=True)
            self.sync_button.clicked.connect(show_sync or (lambda: open_sync_settings(self.status)))
            layout.addWidget(self.sync_button)
        layout.addSpacing(8)
        heading = label(t("Auf dem Server", "On the server"))
        heading.setObjectName("settingsSectionTitle")
        layout.addWidget(heading)
        self.sections_select = QComboBox()
        self.sections_select.setAccessibleName(heading.text())
        layout.addWidget(self.sections_select)
        self.tabs = tabs = QTabWidget()
        tabs.setMinimumHeight(108)
        self.sections_select.currentIndexChanged.connect(tabs.setCurrentIndex)
        tabs.currentChanged.connect(self.sections_select.setCurrentIndex)
        self.sections = {}
        for key, title in (
            ("tasks", t("Aufträge", "Tasks")),
            ("backup", t("Gerätesicherungen", "Device backups")),
            ("memory", t("Geteiltes Gedächtnis", "Shared memory")),
        ):
            area = QScrollArea()
            area.setWidgetResizable(True)
            page = QWidget()
            rows = QVBoxLayout(page)
            rows.setContentsMargins(PAGE_MARGIN, PAGE_SPACING, PAGE_MARGIN, PAGE_SPACING)
            content = label("")
            content.setTextInteractionFlags(Qt.TextSelectableByMouse)
            rows.addWidget(content)
            rows.addStretch()
            area.setWidget(page)
            tabs.addTab(area, title)
            self.sections[key] = content
            self.sections_select.addItem(title)
        layout.addWidget(tabs, 1)
        self.controls = controls = QHBoxLayout()
        controls.setDirection(QHBoxLayout.TopToBottom)
        self.refresh_button = QPushButton(t("Aktualisieren", "Refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        controls.addWidget(self.refresh_button)
        self.browser = QPushButton(t("Im Browser verwalten", "Manage in browser"))
        menu = QMenu(self.browser)
        for key, title in (("devices", t("Geräte", "Devices")), ("connections", t("Dienstzugänge", "Service access")),
                           ("backups", t("Gerätesicherungen", "Device backups")), ("home", t("Startseite", "Home page"))):
            menu.addAction(title).triggered.connect(lambda _, page=key: self.open_browser(page))
        self.browser.setMenu(menu)
        controls.addWidget(self.browser)
        self.disconnect_button = QPushButton(t("Verbindung trennen", "Disconnect"))
        self.disconnect_button.clicked.connect(self.prepare_disconnect)
        controls.addWidget(self.disconnect_button)
        layout.addLayout(controls)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)

    @staticmethod
    def local_action(layout, filename, title, hint, callback):
        if not (desktop_files / filename).is_file():
            return None
        from settings_navigation import SectionButton
        button = SectionButton(title, hint, compact=True)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < max(self.tabs.tabBar().sizeHint().width(), sum(
            b.sizeHint().width() for b in (self.refresh_button, self.browser, self.disconnect_button)) + 24)
        self.controls.setDirection(QHBoxLayout.TopToBottom if compact else QHBoxLayout.LeftToRight)
        self.tabs.tabBar().setVisible(not compact)
        self.sections_select.setVisible(compact)

    def showEvent(self, event):
        super().showEvent(event)
        if self.embedded:
            self.refresh()

    def set_connected(self, connected):
        self.set_role(connected=connected)
        self.browser.setEnabled(connected)
        self.disconnect_button.setEnabled(connected)
        self.system_access_button.setEnabled(connected)
        for button in (self.computer, self.programs):
            if button is not None:
                button.setEnabled(connected and button not in self.choosers)
        if not connected:
            self.config = None
            self.system_access_button.setChecked(False)
            for content in self.sections.values():
                content.clear()

    def activate_local(self, button):
        if button is None:
            self.status.setText(t("Dieses Fenster ist nicht installiert.", "This window is not installed."))
        elif button.isEnabled():
            button.setFocus()
            button.click()

    def open_computer(self):
        self.open_chooser(self.computer, "computer", t(
            "Die Einstellung „Befehle auf diesem Rechner“ ließ sich nicht öffnen. Prüfe die Serververbindung.",
            "Could not open “Commands on this computer”. Check the server connection."))

    def open_programs(self):
        self.open_chooser(self.programs, "server-programs", t(
            "Die Programme für Lumen konnten nicht geöffnet werden. Prüfe die Serververbindung.",
            "Could not open the programs for Lumen. Check the server connection."))

    def open_chooser(self, button, command, failure):
        """A setting that only the service's own command changes, in the window it opens."""
        from PySide6.QtCore import QProcess
        import lumen_service

        process = QProcess(self)
        self.choosers.add(button)
        button.setEnabled(False)

        def finished(code):
            self.choosers.discard(button)
            button.setEnabled(self.config is not None)
            if code:
                self.status.setText(failure)
            else:
                self.refresh()
            if button.isEnabled() and self.isVisible():
                button.setFocus()
            process.deleteLater()

        process.finished.connect(lambda code, _status: finished(code))
        process.errorOccurred.connect(lambda error: finished(1) if error == QProcess.FailedToStart else None)
        try:
            process.start(str(lumen_service.program()), [command])
        except (OSError, RuntimeError):
            finished(1)

    def prepare_disconnect(self):
        if self.worker and self.worker.isRunning():
            return
        if self.config is None:  # enabled without a connection only for one that cannot be read
            self.offer_to_set_aside()
            return
        self.refresh_button.setEnabled(False)
        self.disconnect_button.setEnabled(False)
        self.system_access_button.setEnabled(False)
        pending = getattr(self, "disconnect_pending", None)
        if pending:
            self.start_disconnect(pending)
            return
        self.worker = Worker(lambda: client.request(self.config, "/bridge/disconnect"), self)
        self.worker.finished.connect(self.confirm_disconnect)
        self.worker.start()

    def confirm_disconnect(self):
        self.system_access_button.setEnabled(True)
        self.refresh_button.setEnabled(True)
        self.disconnect_button.setEnabled(True)
        if self.worker.error:
            self.status.setText(t(
                "Trennung nicht bestätigt. Verbindung und Daten bleiben erhalten. Prüfe den Server und versuche es erneut.",
                "Disconnection not confirmed. The connection and data are preserved. Check the server and retry."))
            self.offer_local_disconnect()
            return
        capabilities = set(self.worker.result.get("capabilities", []))
        groups = [
            ({"chat", "code", "media", "inbox"}, t("Server-Apps Chat & Meet, Code, Audio Studio und Inbox", "Chat & Meet, Code, Audio Studio and Inbox server apps")),
            ({"notes", "memory", "memory_sync", "preferences_sync", "projects", "drive", "vault_sync"},
             t("Abgleich und Zugriff auf freigegebene Notizen, Gedächtnis, Projekte, Drive, Einstellungen und Lumen Vault", "Synchronization and access to shared notes, memory, projects, Drive, preferences and Lumen Vault")),
            ({"backup"}, t("Neue Sicherungen und Zugriff auf bisherige Serversicherungen über diese Verbindung", "New backups and access to previous server backups through this connection")),
            ({"tasks", "artifacts", "notifications", "desktop", "approvals"}, t("Servergespräche, Ergebnisse, Benachrichtigungen und Desktop-Übergaben", "Server conversations, results, notifications and desktop handoffs")),
            ({"manage", "wake", "system_read", "device_control", "services", "inbox", "household"}, t("Geräteverwaltung, Systemabfragen und weitere freigegebene Serverdienste", "Device management, system queries and other granted server services")),
        ]
        lost = "\n".join("• " + text for keys, text in groups if keys & capabilities)
        dialog = QMessageBox(self)
        dialog.setWindowTitle(t("Lumen · Verbindung trennen", "Lumen · Disconnect"))
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(self.config["server"] + "\n\n" + t("Das fällt für diesen Desktop weg:", "This desktop loses:") + "\n" + lost)
        dialog.setInformativeText(drafts_go() + "\n\n" + t(
            "„Befehle auf diesem Rechner“ wird ausgeschaltet und laufende Befehle enden. Auch das KI-Modell dieses Rechners benutzt Lumen dann nicht mehr; soll Lumen es wieder benutzen, setz den Haken nach dem Wiederherstellen neu. Lokale Originale bleiben erhalten. Kontodaten und Sicherungen bleiben auf dem Server; das Gerät wird dort als getrennt / verwaist angezeigt. Über die Sicherungen entscheidest du anschließend im Server. Bereits gestartete Serveraufträge und Automationen laufen weiter. Ein neuer Server erhält keine automatische vollständige Datenübernahme.",
            "“Commands on this computer” is turned off and running commands end. Lumen also stops using this computer’s AI model; to use it again, tick its box again after restoring the connection. Local originals are preserved. Account data and backups stay on the server; the device remains visible as disconnected / orphaned. Decide what to do with backups on the server afterwards. Existing server jobs and automations continue. Connecting another server does not migrate all your data."))
        cancel = dialog.addButton(t("Abbrechen", "Cancel"), QMessageBox.RejectRole)
        proceed = dialog.addButton(t("Trennen und Daten behalten", "Disconnect and keep data"), QMessageBox.AcceptRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() != proceed:
            return
        self.disconnect_pending = dict(self.config)
        self.start_disconnect(self.disconnect_pending)

    def offer_to_set_aside(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(t("Lumen · Verbindung trennen", "Lumen · Disconnect"))
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(t("Die gespeicherte Serververbindung lässt sich nicht lesen.",
                         "The saved server connection cannot be read."))
        dialog.setInformativeText(t(
            "Sie wird beiseitegelegt, nicht gelöscht. Kennt dein Server dieses Gerät noch, entferne es dort unter Geräte.\n\n„Befehle auf diesem Rechner“ wird ausgeschaltet und laufende Befehle enden. Auch das KI-Modell dieses Rechners benutzt Lumen dann nicht mehr.",
            "It is set aside, not deleted. If your server still knows this device, remove it there under Devices.\n\n“Commands on this computer” is turned off and running commands end. Lumen also stops using this computer’s AI model.")
            + " " + drafts_go())
        cancel = dialog.addButton(t("Abbrechen", "Cancel"), QMessageBox.RejectRole)
        proceed = dialog.addButton(t("Verbindung trennen", "Disconnect"), QMessageBox.AcceptRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() == proceed:
            self.start_disconnect(None, local=True)

    def start_disconnect(self, config, local=False):
        """`config` None: the connection that cannot be read is set aside."""
        self.local_only = local
        self.system_access_button.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.disconnect_button.setEnabled(False)
        self.worker = Worker(client.set_unreadable_aside if config is None else
                             lambda: client.disconnect(config, local), self)
        self.worker.finished.connect(self.disconnected)
        self.worker.start()

    def offer_local_disconnect(self):
        """The server cannot confirm: this desktop can still let go, by the person's own choice."""
        config = dict(self.config)
        dialog = QMessageBox(self)
        dialog.setWindowTitle(t("Lumen · Verbindung trennen", "Lumen · Disconnect"))
        dialog.setTextFormat(Qt.PlainText)
        dialog.setText(config["server"])
        dialog.setInformativeText(t(
            "Der Server hat die Trennung nicht bestätigt. Kennt er dieses Gerät noch, behält es dort seinen Zugang, bis du es unter Geräte entfernst.\n\n„Befehle auf diesem Rechner“ wird ausgeschaltet und laufende Befehle enden. Auch das KI-Modell dieses Rechners benutzt Lumen dann nicht mehr.",
            "The server did not confirm the disconnection. If it still knows this device, the device keeps its access there until you remove it under Devices.\n\n“Commands on this computer” is turned off and running commands end. Lumen also stops using this computer’s AI model.")
            + " " + drafts_go())
        cancel = dialog.addButton(t("Abbrechen", "Cancel"), QMessageBox.RejectRole)
        proceed = dialog.addButton(t("Nur auf diesem Desktop trennen", "Disconnect on this desktop only"), QMessageBox.AcceptRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() == proceed:
            self.start_disconnect(config, local=True)

    def disconnected(self):
        self.refresh_button.setEnabled(True)
        if self.worker.error:
            self.system_access_button.setEnabled(self.config is not None)
            self.disconnect_button.setEnabled(True)
            self.status.setText(t(
                "Keine sichere Bestätigung. Prüfe den Gerätestatus im Server; erneut trennen ist sicher. Lokale Daten wurden nicht gelöscht.",
                "No reliable confirmation. Check the device on the server; retrying disconnect is safe. No local data was deleted."))
            if not self.local_only:
                self.offer_local_disconnect()
            return
        self.identity.setText(t("Verbindung getrennt", "Disconnected"))
        self.disconnect_pending = None
        # Without the server's answer it still counts this desktop as connected: nothing to decide about backups yet.
        self.status.setText(
            t("Auf diesem Desktop getrennt. Kennt der Server dieses Gerät noch, entferne es dort unter Einstellungen → Verbindungen und Geräte → Geräte.", "Disconnected on this desktop. If the server still knows this device, remove it there under Settings → Connections and devices → Devices.")
            if self.local_only else
            t("Daten behalten. Im Server unter Einstellungen → Verbindungen und Geräte → Geräte über die Sicherungen entscheiden.", "Data preserved. Decide what to do with backups under Settings → Connections and devices → Devices on the server."))
        self.set_connected(False)

    def change_system_access(self):
        enabled = self.system_access_button.isChecked()
        self.refresh_button.setEnabled(False)
        self.system_access_button.setEnabled(False)
        self.disconnect_button.setEnabled(False)
        self.worker = Worker(lambda: client.set_system_access(enabled), self)
        self.worker.finished.connect(self.system_access_changed)
        self.worker.start()

    def system_access_changed(self):
        if self.worker.error:
            self.status.setText(self.worker.error)
            self.system_access_button.setChecked(client.system_access_allowed(self.config))
            self.system_access_button.setEnabled(True)
            self.disconnect_button.setEnabled(True)
            self.refresh_button.setEnabled(True)
        else:
            self.refresh()

    def open_browser(self, page):
        if self.config is not None:
            open_server_page(page, self.status, self.config)

    def refresh(self):
        if self.busy():
            return
        self.refresh_button.setEnabled(True)
        self.set_connected(False)
        try:
            self.config = client.read_config()
        except client.Unreadable:
            self.status.setText(t("Die gespeicherte Serververbindung lässt sich nicht lesen.",
                                  "The saved server connection cannot be read."))
            self.identity.setText(t(
                "Trenne sie unten mit „Verbindung trennen“. Füge diesen Desktop dann in deinem Lumen Server neu hinzu: Einstellungen → Verbindungen und Geräte → Geräte → Gerät hinzufügen → Lumen Desktop.",
                "Remove it with “Disconnect” below. Then add this desktop again in your Lumen Server: Settings → Connections and devices → Devices → Add device → Lumen Desktop."))
            self.disconnect_button.setEnabled(True)
            return
        except (OSError, ValueError):
            self.identity.setText(t("Noch nicht verbunden", "Not connected yet"))
            self.status.setText(t(
                "Öffne deinen Lumen Server im Browser und wähle Einstellungen → Verbindungen und Geräte → Geräte → Gerät hinzufügen → Lumen Desktop.",
                "Open your Lumen Server in a browser and choose Settings → Connections and devices → Devices → Add device → Lumen Desktop."))
            return
        if getattr(self, "disconnect_pending", None) != self.config:
            self.disconnect_pending = None
        self.set_connected(True)
        self.disconnect_button.setEnabled(False)
        self.system_access_button.setEnabled(False)
        self.system_access_button.setChecked(client.system_access_allowed(self.config))
        self.identity.setText(" · ".join(filter(None, (self.config["server"], self.config.get("device_id")))))
        self.status.setText(t("Verbindung wird geprüft …", "Checking connection …"))
        self.refresh_button.setEnabled(False)

        # Looking at a connection must never initialize or change a grant.
        self.worker = Worker(lambda: client.request(self.config, "/bridge/connection"), self)
        self.worker.finished.connect(self.loaded)
        self.worker.start()

    def loaded(self):
        self.refresh_button.setEnabled(True)
        self.system_access_button.setEnabled(True)
        self.disconnect_button.setEnabled(True)
        if self.worker.error:
            self.status.setText(
                t(
                    "Der Server ist gerade nicht erreichbar oder die Verbindung wurde beendet. Bereits geladene Angaben werden ausgeblendet.",
                    "The server is unavailable or the connection has ended. Previously loaded details are hidden.",
                )
            )
            return
        data = self.worker.result
        self.system_access_button.setChecked(
            client.system_access_allowed(self.config) and "system_read" in data["capabilities"]
        )
        self.status.setText(t("Verbunden · ", "Connected · ") + data["name"])
        try:
            from sync_identity import Outdated, outdated
        except ImportError:
            pass  # Standalone connector without the native apps.
        else:
            if outdated(self.config):
                self.status.setText(str(Outdated()))
        states = {
            "completed": t("Erledigt", "Completed"),
            "running": t("Läuft", "Running"),
            "device_running": t("Läuft auf Desktop", "Running on desktop"),
            "queued": t("Wartet", "Queued"),
            "waiting_device": t("Wartet auf Desktop", "Waiting for desktop"),
            "waiting_approval": t("Wartet auf Erlaubnis oder Teilaufträge", "Waiting for permission or subtasks"),
            "interrupted": t("Unterbrochen", "Interrupted"),
            "failed": t("Fehlgeschlagen", "Failed"),
            "cancelled": t("Abgebrochen", "Cancelled"),
            "paused": t("Angehalten", "Paused"),
            "pause_requested": t("Wird angehalten", "Pausing"),
        }
        denied = t("Für dieses Gerät nicht freigegeben.", "Not shared with this device.")

        def state(row):
            if row["state"] == "waiting_approval" and "waits_for_part" in row:  # an older server says only the state
                return t("Wartet, bis die Arbeit fertig ist", "Waiting for the work to finish") if row["waits_for_part"] else t("Wartet auf Erlaubnis", "Waiting for permission")
            if row["state"] == "queued" and row.get("engine_trace"):
                return t("Wartet auf das Modell", "Waiting for the model")
            return states.get(row["state"], row["state"])

        self.sections["tasks"].setText(
            "\n\n".join(
                row["title"]
                + "\n"
                + state(row)
                + " · "
                + ("Server" if row["target"] == "server" else "Desktop")
                for row in data["tasks"]
            )
            or (t("Noch keine Aufträge.", "No tasks yet.") if "tasks" in data["capabilities"] else denied)
        )
        backup = data["backup"]
        backup_states = {
            "running": t("Läuft", "Running"),
            "completed": t("Abgeschlossen", "Completed"),
            "failed": t("Fehlgeschlagen", "Failed"),
            "cancelled": t("Abgebrochen", "Cancelled"),
        }
        backup_errors = {
            "quota": t("Speichergrenze erreicht", "Storage quota reached"),
            "unavailable": t("Sicherungsziel nicht erreichbar", "Backup destination unavailable"),
            "storage": t("Speicherfehler", "Storage error"),
            "client": t("Fehler auf dem Desktop", "Desktop error"),
        }
        self.sections["backup"].setText(
            (
                t("Gemeldeter Zustand", "Reported state")
                + "\n"
                + backup_states.get(backup.get("backup_state"), t("Noch nicht gemeldet", "Not reported yet"))
                + (
                    " · " + backup_errors.get(backup["backup_error"], t("Fehler gemeldet", "Error reported"))
                    if backup.get("backup_error")
                    else ""
                )
                + "\n\n"
            )
            + "\n\n".join(
                title + "\n" + (backup.get(key) or "—")
                for key, title in (
                    ("last_backup", t("Letzte Sicherung", "Last backup")),
                    ("last_check", t("Vollständig geprüft", "Fully checked")),
                    ("last_restore", t("Wiederhergestellt", "Restored")),
                )
            )
            if backup
            else denied
        )
        memory = data["memory"]
        self.sections["memory"].setText(
            (
                t("Vom Desktop bestätigter Abgleich", "Sync acknowledged by desktop")
                + "\n"
                + str(memory["memory_synced_count"])
                + t(" Erinnerungen\n", " memories\n")
                + str(memory["memory_synced_at"] or t("Noch nicht bestätigt", "Not acknowledged yet"))
                + "\n\n"
                + t(
                    'Persönliche Notizen bleiben getrennt. Freigaben verwaltest du im Server; lokal kannst du Erinnerungen in den Gedächtniseinstellungen ausschließen.',
                    'Personal notes remain separate. Manage sharing on the server; exclude memories locally in the memory settings.',
                )
            )
            if memory
            else denied
        )


def main():
    from appearance import apply_design, DEFAULT_DESIGN

    arguments = sys.argv[1:]
    delivery = None
    if len(arguments) >= 2 and arguments[0] == "--config-dir":
        client.ROOT = Path(arguments[1]); client.CONFIG = client.ROOT / "connection.json"
        arguments = arguments[2:]
    if len(arguments) >= 2 and arguments[0] == "--delivery":
        delivery = arguments[1]; arguments = arguments[2:]
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Lumen Server Connection")
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    dialogs = {
        "--artifact": ArtifactDialog,
        "--handoff": HandoffDialog,
        "--launch": LaunchDialog,
        "--snapshot": SnapshotDialog,
    }
    if delivery is not None and (len(arguments) != 2 or arguments[0] not in dialogs or not client.accept_delivery(delivery, arguments[0], arguments[1])):
        return 0
    dialog = (
        dialogs[arguments[0]](arguments[1])
        if len(arguments) == 2 and arguments[0] in dialogs
        else ConnectionDialog()
        if arguments == ["--status"]
        else PairingDialog(arguments[0] if len(arguments) == 1 else "")
    )
    dialog.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
