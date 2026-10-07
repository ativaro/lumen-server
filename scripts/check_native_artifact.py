# ruff: noqa: E402
# Native module path must be configured before importing the installed Qt dialog.
"""Synthetic native consent test; never launches an external application."""

import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LUMEN_LANGUAGE"] = "de"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "desktop"))
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt
from PySide6.QtGui import QDesktopServices
import lumen_connect_gui as gui

app = QApplication.instance() or QApplication([])


def wait(predicate):
    for _ in range(200):
        app.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError("Native artifact dialog did not reach expected state")


with tempfile.TemporaryDirectory() as directory:
    config = Path(directory) / "connection.json"
    config.write_text(json.dumps({"server": "https://lumen.example.test", "token": "synthetic"}))
    action = dict(
        id=str(uuid4()), file_id=str(uuid4()), name="Prüfbericht.md", size=42, state="pending", revision=1
    )
    calls = []

    def request(_, path, body=None):
        calls.append(body)
        return action if body is None else {"ok": True}

    with (
        patch.object(gui.client, "CONFIG", config),
        patch.object(gui.client, "request", side_effect=request),
        patch.object(
            gui.client,
            "receive_artifact",
            return_value=dict(path=str(Path(directory) / "verified.md"), revision=2),
        ) as receive,
        patch.object(QDesktopServices, "openUrl", return_value=True) as opening,
    ):
        dialog = gui.ArtifactDialog(action["id"])
        dialog.show()
        wait(lambda: dialog.open.isEnabled())
        assert receive.call_count == 0 and opening.call_count == 0
        QTest.mouseClick(dialog.open, Qt.LeftButton)
        wait(lambda: not dialog.isVisible())
        assert receive.call_count == 1 and opening.call_count == 1
        assert calls[-1] == {"state": "completed", "revision": 2}
        denied = gui.ArtifactDialog(action["id"])
        denied.show()
        wait(lambda: denied.open.isEnabled())
        QTest.mouseClick(denied.decline, Qt.LeftButton)
        wait(lambda: not denied.isVisible())
        assert opening.call_count == 1 and calls[-1] == {"state": "declined", "revision": 1}
print("PASS: native confirmation required; decline never downloads or opens a file.")
