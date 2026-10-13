"""Native UI contract check with synthetic metadata; no real account is paired."""

import os
from pathlib import Path
import sys
import tempfile
import json
from types import ModuleType, SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "desktop"))


def main():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt, QSettings
    import lumen_connect_gui as gui
    from appearance import apply_design, DEFAULT_DESIGN

    app = QApplication.instance() or QApplication([])
    apply_design(app, QSettings("Lumen", "Assistant").value("appearance", DEFAULT_DESIGN))
    calls = []
    details = dict(
        server="https://lumen.example.test", name="Mein Desktop", account="Alex", email="alex@example.test"
    )

    def request(uri, action):
        calls.append(action)
        return details

    def approve(uri, capabilities=None):
        calls.append("approve")
        return {"watching": True}

    def wait(predicate):
        for _ in range(300):
            app.processEvents()
            if predicate():
                return
            QTest.qWait(10)
        raise AssertionError("Native pairing did not reach the expected state")

    # A malformed identity reply must become a visible error, never a saved connection.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "connection.json"
        config = {"device_id": str(uuid4()), "token": "a" * 43, "backup_token": "b" * 43}
        with (
            patch.object(gui.client, "ROOT", Path(directory)),
            patch.object(gui.client, "CONFIG", path),
            patch.object(gui.client, "pairing_request", return_value=config),
            patch.object(gui.client, "request", return_value={}),
        ):
            try:
                gui.accept_pairing("synthetic")
            except ValueError:
                pass
            else:
                raise AssertionError("Malformed device identity accepted")
            assert not path.exists()

    # Existing data must never be opted into upload merely by pairing a new server.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "connection.json"
        local = Path(directory) / "local-note.md"
        local.write_text("Keep this note locally")
        config = dict(server=details["server"], device_id=str(uuid4()), token="a" * 43,
                      backup_token="b" * 43, capabilities=["notes", "memory_sync", "projects", "preferences_sync"])
        settings = ModuleType("sync_settings")
        settings.prepare_connection = lambda: gui.client.read_config()
        def unexpected(*args, **kwargs):
            raise AssertionError("Pairing activated a local data upload")
        settings.configure = unexpected
        memory = ModuleType("memory_sync"); memory.configure = unexpected
        memory.connection_scope = lambda _: "synthetic"
        notes = ModuleType("wissen_sync"); notes.sync_config = unexpected
        local_store = ModuleType("lumen_store"); local_store.Store = lambda: object()
        notebooks = ModuleType("wissen_data"); notebooks.activate = unexpected; notebooks.Notebook = unexpected
        with (
            patch.dict(sys.modules, {"sync_settings": settings, "memory_sync": memory, "wissen_sync": notes,
                                    "lumen_store": local_store, "wissen_data": notebooks}),
            patch.object(gui.client, "ROOT", Path(directory)),
            patch.object(gui.client, "CONFIG", path),
            patch.object(gui.client, "pairing_request", return_value=config),
            patch.object(gui.client, "request", return_value={"device_id": config["device_id"]}),
            patch.object(gui.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
        ):
            result = gui.accept_pairing("synthetic", config["capabilities"])
            assert result == {"watching": True, "sync_errors": []}
            assert json.loads(path.read_text())["device_id"] == config["device_id"]
            assert local.read_text() == "Keep this note locally"

    gui.client.pairing_request = request
    gui.accept_pairing = approve
    uri = "lumen-server://pair?" + urlencode(dict(server=details["server"], id=str(uuid4()), code="x" * 43))
    with tempfile.TemporaryDirectory() as directory:
        gui.client.ROOT = Path(directory)
        gui.client.CONFIG = Path(directory) / "connection.json"
        dialog = gui.PairingDialog(uri)
        dialog.show()
        wait(lambda: dialog.approve.isEnabled())
        assert calls == ["preview"] and not gui.client.CONFIG.exists()
        output = root / "output/native-pairing.png"
        output.parent.mkdir(parents=True, exist_ok=True)
        assert dialog.grab().save(str(output))
        QTest.mouseClick(dialog.approve, Qt.LeftButton)
        wait(lambda: "ist verbunden" in dialog.title.text())
        assert "Datenabgleich" in dialog.status.text()
        assert calls == ["preview", "approve"]
        dialog.accept()
        calls.clear()
        declined = gui.PairingDialog(uri)
        declined.show()
        wait(lambda: declined.approve.isEnabled())
        QTest.mouseClick(declined.decline, Qt.LeftButton)
        wait(lambda: not declined.isVisible())
        assert calls == ["preview", "decline"]
        assert not gui.client.CONFIG.exists()
    print("PASS: native consent and rejection, identity validation, pairing preserves local data without enabling upload.")


if __name__ == "__main__":
    main()
