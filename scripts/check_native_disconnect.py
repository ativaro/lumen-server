"""Synthetic native disconnect UI: cancellation, lost acknowledgement, safe retry."""
# Manuell, nicht in Prüfläufen: lenkt nur XDG_CONFIG_HOME/XDG_DATA_HOME um, nicht HOME und XDG_RUNTIME_DIR.

import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "desktop"))


def main():
    with tempfile.TemporaryDirectory() as directory:
        os.environ["XDG_CONFIG_HOME"] = directory
        os.environ["XDG_DATA_HOME"] = directory
        from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
        from PySide6.QtTest import QTest
        from PySide6.QtCore import QTimer, Qt
        import lumen_connect_gui as gui

        overview = ModuleType("sync_overview")
        overview.widget = lambda parent: QWidget(parent)
        app = QApplication.instance() or QApplication([])
        config = dict(server="https://lumen.example.test", device_id=str(uuid4()), token="synthetic")
        capabilities = ["backup", "tasks", "notes", "vault_sync"]
        calls = []
        fail = True

        def request(config, path, body=None):
            nonlocal fail
            if path == "/bridge/connection":
                return dict(
                    name="Test desktop", capabilities=capabilities, tasks=[], backup=None, memory=None
                )
            assert path == "/bridge/disconnect"
            if body is None:
                return dict(capabilities=capabilities)
            calls.append("disconnect")
            if fail:
                fail = False
                raise OSError("Synthetic lost acknowledgement")
            return dict(ok=True, device_id=config["device_id"])

        def wait(predicate):
            for _ in range(300):
                app.processEvents()
                if predicate():
                    return
                QTest.qWait(10)
            raise AssertionError("Native disconnect did not reach expected state")

        def choose(text):
            modal = app.activeModalWidget()
            if not isinstance(modal, QMessageBox):
                QTimer.singleShot(20, lambda: choose(text))
                return
            assert "lokal" in modal.informativeText().lower()
            assert "verwaist" in modal.informativeText()
            output = root / "output/playwright/native-disconnect.png"
            output.parent.mkdir(parents=True, exist_ok=True)
            assert modal.grab().save(str(output))
            QTest.mouseClick(next(b for b in modal.buttons() if b.text() == text), Qt.LeftButton)

        with (
            patch.dict(sys.modules, {"sync_overview": overview}),
            patch.object(gui.client, "ROOT", Path(directory)),
            patch.object(gui.client, "CONFIG", Path(directory) / "connection.json"),
            patch.object(gui.client, "request", request),
            patch.object(gui.client, "initialize_system_access", lambda _: None),
            patch.object(gui.client, "system_access_allowed", lambda _: False),
        ):
            gui.client.save_private(gui.client.CONFIG, json.dumps(config))
            dialog = gui.ConnectionDialog()
            dialog.show()
            wait(lambda: dialog.disconnect_button.isEnabled())
            QTimer.singleShot(50, lambda: choose("Abbrechen"))
            dialog.prepare_disconnect()
            wait(lambda: dialog.disconnect_button.isEnabled() and not dialog.worker.isRunning())
            assert not calls and gui.client.CONFIG.exists()
            QTimer.singleShot(50, lambda: choose("Trennen und Daten behalten"))
            dialog.prepare_disconnect()
            wait(lambda: "Keine sichere Bestätigung" in dialog.status.text())
            assert calls == ["disconnect"] and gui.client.CONFIG.exists()
            dialog.prepare_disconnect()
            wait(lambda: dialog.identity.text() == "Verbindung getrennt")
            assert calls == ["disconnect", "disconnect"] and not gui.client.CONFIG.exists()
            assert len(list(Path(directory).glob("disconnected-*.json"))) == 1
            dialog.close()
    print(
        "PASS: native impact preview, cancel, lost response, safe retry, archived credentials; synthetic data only"
    )


if __name__ == "__main__":
    main()
