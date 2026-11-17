"""The crates under rust/shared are the unchanged copies of their pinned Desktop revisions."""
from pathlib import Path
import runpy


def test_shared_crate_copies_and_notices_match_their_pins():
    script = Path(__file__).resolve().parents[1] / "scripts/update_shared_crates.py"
    pins = runpy.run_path(str(script))["main"]([])
    assert "src/main.rs" in pins["document-core"]["files"]
    assert all(len(pin["source"]["revision"]) == 40 for pin in pins.values())
