"""Child of the opt-in live test; never run against a personal desktop profile."""
# Manuell: lädt die installierte Desktop-Version; Agenten starten es nicht in Prüfläufen. Ohne Aufrufer.

import sys
import time
from pathlib import Path

assert (Path.home() / "config/lumen-server/connection.json").is_file()
sys.path[:0] = sys.argv[1:3]
from PySide6.QtWidgets import QApplication  # noqa: E402 — explicit test checkout
from lumen_connect_gui import HandoffDialog, ConnectionDialog, client  # noqa: E402

app = QApplication([])
connection_mode = sys.argv[3] == "--connection"
if connection_mode:
    client.synchronize(client.read_config())
    assert any(row["body"] == "Only synthetic offline memory." for row in client.shared_memories())
dialog = ConnectionDialog() if connection_mode else HandoffDialog(sys.argv[3])
dialog.show()


def wait(predicate, seconds):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert predicate(), dialog.status.text()


try:
    if connection_mode:
        wait(lambda: dialog.refresh_button.isEnabled(), 15)
        assert "Connected" in dialog.status.text()
        assert "1" in dialog.sections["memory"].text()
        assert "Completed" in dialog.sections["tasks"].text()
    else:
        wait(lambda: dialog.start_button.isEnabled(), 15)
        assert not dialog.running and dialog.backend is None
        dialog.start_button.click()
        wait(lambda: dialog.running, 15)
        wait(lambda: "Result saved on the server" in dialog.status.text(), 65)
        assert "120" in dialog.content.toPlainText() and "R-42" in dialog.content.toPlainText()
    wait(lambda: not dialog.worker.isRunning(), 5)
finally:
    if not connection_mode:
        dialog.shutdown()
    if dialog.worker:
        dialog.worker.wait(16000)
    dialog.close()
    app.processEvents()
