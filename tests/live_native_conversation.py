"""Isolated installed Qt backend, used by test_engine_live only."""
# Manuell: lädt die installierte Desktop-Version; Agenten starten es nicht in Prüfläufen. Ohne Aufrufer.

import json
from pathlib import Path
import sys
import time

sys.path.insert(0, sys.argv[1])
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from desktop_backend import DesktopBackend, PREFIX, _workers

app = QApplication([])
backend = DesktopBackend(str(Path.home() / "state"))
backend.settings = QSettings(str(Path.home() / "conversation.ini"), QSettings.IniFormat)
results, errors = [], []
backend.completed.connect(lambda *value: results.append(value))
backend.failed.connect(errors.append)


def wait(predicate):
    until = time.monotonic() + 100
    while not predicate() and time.monotonic() < until:
        app.processEvents()
        time.sleep(0.02)
    assert predicate(), errors


try:
    assert backend.set_execution("server")
    wait(lambda: not _workers)
    backend.server_model = "qualification/lumen-test"
    if len(sys.argv) > 2:
        backend.select_session(PREFIX + backend.binding + "/" + sys.argv[2])
        wait(lambda: bool(backend.messages) and not backend.busy and not _workers)
        assert "R-42" in str(backend.messages)
        results.clear()
        backend.send(
            "Repeat the invoice number and amount from our previous conversation. One short sentence, no tools."
        )
    else:
        file = Path.home() / "Selected.md"
        file.write_text("Invoice R-42 is for 120 CHF.")
        backend.send(
            "Read the selected file. State only the invoice number and amount. No tools.",
            [(str(file), "text/markdown")],
        )
    wait(lambda: bool(results) and not backend.busy)
    assert results[-1][0] and "R-42" in results[-1][1] and "120" in results[-1][1], results
    print(json.dumps(dict(id=backend.identity(), result=results[-1][1])))
finally:
    backend.shutdown()
    wait(lambda: not _workers)
