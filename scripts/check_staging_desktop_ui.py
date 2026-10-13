#!/usr/bin/env python3
"""Exercise the real simulator window and its staging workers, with retained evidence."""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import tempfile
import urllib.error

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QPoint, QProcess, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from staging_desktop_simulator import API, DEFAULT_STATE, ORIGIN, save
from staging_desktop_window import Window


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="Only local window controls, no staging requests")
    args = parser.parse_args()
    output = DEFAULT_STATE / "ui-reports" / (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}")
    output.mkdir(parents=True, mode=0o700)
    if not args.offline:
        try:
            API().call("/api/status")
        except (urllib.error.URLError, TimeoutError) as error:
            save(output / "summary.json", {"status": "BLOCKED", "reason": "Staging unavailable", "http": getattr(error, "code", None)})
            print(json.dumps({"status": "BLOCKED", "evidence": str(output)}))
            return 2
    fixture = tempfile.TemporaryDirectory(prefix="lumen-ui-") if args.offline else None
    state = Path(fixture.name) if fixture else DEFAULT_STATE
    if fixture:
        save(state / "account.json", {"server": ORIGIN, "simulator": "lumen-staging-v1", "email": "desktop-simulator-ui@test.invalid", "password": "synthetic-unused"})
    app = QApplication.instance() or QApplication([])
    window = Window(state)
    window.show()
    checks = []

    def click_and_wait(button, command):
        QTest.mouseClick(button, Qt.LeftButton)
        assert window.command == command, f"{command}: button did not start worker"
        deadline = time.monotonic() + 900
        while window.process.state() != QProcess.NotRunning and time.monotonic() < deadline:
            QTest.qWait(100)
        app.processEvents()
        window.timer.stop()
        if window.process.state() != QProcess.NotRunning:
            window.process.terminate()
            if not window.process.waitForFinished(5000):
                window.process.kill()
                window.process.waitForFinished(5000)
            raise TimeoutError("Synthetic test worker exceeded 15 minutes; inspect child workers before retrying.")
        assert window.process.exitStatus() == QProcess.NormalExit
        assert window.process.exitCode() == 0, window.status.text() + ": " + window.output.toPlainText()
        assert window.test.isEnabled() and window.sync.isEnabled()
        checks.append(command)

    status = 1
    try:
        QTest.qWait(100)
        if not args.offline:
            click_and_wait(window.status_button, "status")
        for box in window.profiles.values():
            QTest.mouseClick(box, Qt.LeftButton, pos=QPoint(10, box.height() // 2))
            assert not box.isChecked()
        QTest.mouseClick(window.sync, Qt.LeftButton)
        assert "offline" in window.status.text()
        assert window.process.state() == QProcess.NotRunning
        checks.append("offline controls")
        for box in window.profiles.values():
            QTest.mouseClick(box, Qt.LeftButton, pos=QPoint(10, box.height() // 2))
            assert box.isChecked()
        checks.append("profiles re-enabled")
        if not args.offline:
            click_and_wait(window.sync, "tick")
            click_and_wait(window.test, "test")
            report = json.loads((DEFAULT_STATE / "last-report.json").read_text())
            assert report["checks"] and all(c["status"] == "PASS" for c in report["checks"])
            save(output / "functional-report.json", report)
        else:
            # Exercise visible partial/failure reporting without a real server.
            window.display({"measured": "UI fixture", "checks": [{"status": "UNAVAILABLE", "name": "Staging", "detail": "Synthetic missing-function report"}]})
            assert "UNAVAILABLE" in window.output.toPlainText()
            checks.append("missing function remains visible")
        status = 0
    except Exception as error:
        save(output / "failure.json", {"type": type(error).__name__, "detail": str(error)})
    finally:
        window.timer.stop()
        window.grab().save(str(output / "desktop.png"))
        save(output / "summary.json", {"status": "PASS" if status == 0 else "FAIL", "checks": checks, "mode": "offline" if args.offline else "staging",
             "limits": "Qt control window and real staging workers; no full KDE desktop, hardware or model test."})
        window.close()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        if fixture:
            fixture.cleanup()
        print(json.dumps({"status": "PASS" if status == 0 else "FAIL", "evidence": str(output)}))
    return status


if __name__ == "__main__":
    sys.exit(run())
