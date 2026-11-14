"""Control window state transitions without creating accounts or sending network requests."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import pytest

pytest.importorskip("PySide6", reason="The staging desktop window needs Qt for Python on the host.")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from PySide6.QtCore import QProcess
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication
from staging_desktop_simulator import ORIGIN, save
from staging_desktop_window import Window


class Process:
    def __init__(self, result, running=False):
        self.result, self.running = result, running

    def state(self):
        return QProcess.Running if self.running else QProcess.NotRunning

    def readAllStandardOutput(self):
        return json.dumps(self.result).encode()

    def readAllStandardError(self):
        return b""


class WindowChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        save(
            root / "account.json",
            dict(
                server=ORIGIN,
                simulator="lumen-staging-v1",
                email="desktop-simulator-fixture@test.invalid",
                password="synthetic-only",
            ),
        )
        self.window = Window(root)

    def tearDown(self):
        self.window.timer.stop()
        self.window.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def test_incomplete_report_does_not_become_green(self):
        result = dict(
            measured="fixture", checks=[dict(status="UNAVAILABLE", name="Lifecycle", detail="Missing")]
        )
        self.window.process = Process(result)
        self.window.command = "test"
        self.window.finished(2, QProcess.NormalExit)
        self.assertIn("unvollständig", self.window.status.text())
        self.assertIn("UNAVAILABLE", self.window.output.toPlainText())
        self.assertTrue(self.window.test.isEnabled())
        self.window.process = Process({"A": {"online": True}})
        self.window.command = "tick"
        self.window.finished(0, QProcess.NormalExit)
        self.assertIn("UNAVAILABLE", self.window.output.toPlainText())

    def test_failure_stops_retries_and_enables_controls(self):
        self.window.process = Process(
            dict(measured="fixture", checks=[dict(status="FAIL", name="Drive", detail="Failed")])
        )
        self.window.command = "test"
        self.window.timer.start()
        self.window.finished(1, QProcess.NormalExit)
        self.assertFalse(self.window.timer.isActive())
        self.assertTrue(self.window.test.isEnabled())
        self.assertIn("FAIL", self.window.output.toPlainText())

    def test_offline_does_not_launch_worker_and_busy_cannot_close(self):
        self.window.process = Process({})
        for box in self.window.profiles.values():
            box.setChecked(False)
        self.window.tick()
        self.assertIn("offline", self.window.status.text())
        self.window.process.running = True
        event = QCloseEvent()
        self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())


if __name__ == "__main__":
    unittest.main()
