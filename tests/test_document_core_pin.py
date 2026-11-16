"""The document core under rust/shared is the unchanged copy of its pinned Desktop revision."""
from pathlib import Path
import runpy


def test_document_core_copy_and_notices_match_the_pin():
    script = Path(__file__).resolve().parents[1] / "scripts/update_document_core.py"
    pin = runpy.run_path(str(script))["main"]([])
    assert len(pin["source"]["revision"]) == 40 and "src/main.rs" in pin["files"]
