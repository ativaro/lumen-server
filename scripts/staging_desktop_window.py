"""Small local control window for the two staging desktops."""

import json
from pathlib import Path
from PySide6.QtCore import QProcess, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from staging_desktop_simulator import ORIGIN, ROOT, Simulator


class Window(QMainWindow):
    def __init__(self, state):
        super().__init__()
        self.state = Path(state)
        self.setWindowTitle("Lumen Staging Simulator")
        self.resize(840, 670)
        content = QWidget()
        self.setCentralWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        title = QLabel("Lumen Desktop Simulator")
        font = title.font()
        font.setPointSize(22)
        title.setFont(font)
        layout.addWidget(title)
        subtitle = QLabel("STAGING   ·   Zwei isolierte Test-Desktops   ·   Echte HTTPS-Schnittstellen")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        account = Simulator(state).account()
        account_label = QLabel("Testkonto: " + account["email"])
        account_label.setTextInteractionFlags(account_label.textInteractionFlags() | Qt.TextSelectableByMouse)
        layout.addWidget(account_label)
        buttons = QHBoxLayout()
        for title, action in [
            (
                "Staging öffnen",
                lambda: QDesktopServices.openUrl(
                    QUrl(ORIGIN + "/?device=" + Simulator(state).config("A")["device_id"])
                ),
            ),
            ("E-Mail kopieren", lambda: QApplication.clipboard().setText(account["email"])),
            ("Testpasswort kopieren", lambda: self.copy_password(account["password"])),
        ]:
            button = QPushButton(title)
            button.clicked.connect(action)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.profiles = {}
        controls = QHBoxLayout()
        for slot in ("A", "B"):
            box = QCheckBox("Desktop " + slot + " verbunden")
            box.setChecked(True)
            box.setToolTip(
                "Ausgeschaltet: kein Abgleich und kein Kontakt; Server zeigt nach etwa 90 Sekunden offline."
            )
            self.profiles[slot] = box
            controls.addWidget(box)
        layout.addLayout(controls)
        explanation = QLabel(
            "Abgleich alle 10 Sekunden, solange dieses Fenster offen ist.\n"
            "Offline wird im Server nach etwa 90 Sekunden sichtbar. Funktionstests nutzen beide Geräte.\n"
            "Systemwerte sind synthetisch. KDE, Passkeys, KI und Hardware werden hier nicht geprüft."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        actions = QHBoxLayout()
        self.sync = QPushButton("Jetzt abgleichen")
        self.test = QPushButton("Funktionen testen")
        self.status_button = QPushButton("Gerätestatus")
        self.sync.clicked.connect(self.tick)
        self.test.clicked.connect(lambda: self.start("test"))
        self.status_button.clicked.connect(lambda: self.start("status"))
        for button in (self.sync, self.test, self.status_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.status = QLabel("Bereit · persönliche Desktop-Verbindung bleibt unberührt")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName("Prüfergebnis des Staging Simulators")
        layout.addWidget(self.output, 1)
        previous = self.state / "last-report.json"
        if previous.exists():
            self.display(json.loads(previous.read_text()))
        self.process = QProcess(self)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.timer = QTimer(self)
        self.timer.setInterval(10000)
        self.timer.timeout.connect(self.tick)

    def copy_password(self, password):
        QApplication.clipboard().setText(password)
        QTimer.singleShot(
            30000,
            lambda: QApplication.clipboard().clear() if QApplication.clipboard().text() == password else None,
        )

    def busy(self, active):
        for control in [self.sync, self.test, self.status_button, *self.profiles.values()]:
            control.setEnabled(not active)

    def start(self, command, extra=()):
        if self.process.state() != QProcess.NotRunning:
            return
        self.command = command
        self.busy(True)
        self.status.setText("Funktionstests laufen …" if command == "test" else "Staging wird abgeglichen …")
        self.process.start(
            "/usr/bin/python",
            [str(ROOT / "scripts/staging_desktop_simulator.py"), command, "--state", str(self.state), *extra],
        )

    def tick(self):
        selected = [slot for slot, box in self.profiles.items() if box.isChecked()]
        if selected:
            self.start("tick", ["--profiles", *selected])
        elif self.process.state() == QProcess.NotRunning:
            self.status.setText("Beide Desktops offline · kein Hintergrundkontakt")

    def display(self, result):
        if isinstance(result, dict) and "checks" in result:
            text = result["measured"] + "\n\n"
            text += "\n\n".join(
                r["status"] + "  " + r["name"] + "\n" + str(r["detail"]) for r in result["checks"]
            )
            text += "\n\n" + result.get("limits", "")
        else:
            text = json.dumps(result, ensure_ascii=False, indent=2)
        self.output.setPlainText(text)

    def finished(self, code, exit_status):
        raw = bytes(self.process.readAllStandardOutput()).decode()
        error = bytes(self.process.readAllStandardError()).decode()
        try:
            result = json.loads(raw)
        except ValueError:
            result = None
        self.busy(False)
        if code == 2 and self.command == "test" and result is not None:
            self.status.setText("Testlauf unvollständig · Funktionen fehlen noch auf Staging")
            self.display(result)
            self.timer.start()
        elif code != 0 or exit_status != QProcess.NormalExit:
            self.status.setText("Prüfung fehlgeschlagen · Details unten")
            if result is not None:
                self.display(result)
            else:
                self.output.setPlainText(error or "Simulatorprozess abgebrochen.")
            self.timer.stop()
        else:
            self.status.setText(
                "Testlauf abgeschlossen · fehlende Funktionen siehe Ergebnis"
                if self.command == "test"
                else "Staging erreichbar · Abgleich aktiv"
            )
            if self.command != "tick":
                self.display(result)
            self.timer.start()

    def failed(self, error):
        if error == QProcess.FailedToStart:
            self.busy(False)
            self.timer.stop()
            self.status.setText("Simulator konnte nicht gestartet werden.")

    def closeEvent(self, event):
        if self.process.state() != QProcess.NotRunning:
            self.status.setText("Laufenden Test oder Abgleich zuerst abschließen lassen.")
            event.ignore()
            return
        self.timer.stop()
        event.accept()


def show(state):
    app = QApplication.instance() or QApplication([])
    window = Window(state)
    window.show()
    QTimer.singleShot(0, window.tick)
    return app.exec()
