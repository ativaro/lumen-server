"""The crates under rust/shared are the unchanged copies of their pinned Desktop revisions."""
import hashlib
import json
from pathlib import Path
import runpy
import tomllib


def test_shared_crate_copies_and_notices_match_their_pins():
    script = Path(__file__).resolve().parents[1] / "scripts/update_shared_crates.py"
    pins = runpy.run_path(str(script))["main"]([])
    assert "src/main.rs" in pins["document-core"]["files"]
    assert all(len(pin["source"]["revision"]) == 40 for pin in pins.values())


def test_program_notices_cover_their_locks(monkeypatch):
    """`lumen-photo-ai`, `lumen-code-agent` and `lumen-outpost` have their own Cargo.lock; licenses/<program> names every locked
    package with its notice texts."""
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    runpy.run_path(str(scripts / "program_notices.py"))["main"]()


def test_backend_notices_cover_the_locked_crates():
    root = Path(__file__).resolve().parents[1]
    lock = (root / "rust/Cargo.lock").read_bytes()
    notices = root / "licenses/rust"
    manifest = json.loads((notices / "manifest.json").read_text())
    assert manifest["cargo_lock_sha256"] == hashlib.sha256(lock).hexdigest()
    locked = {(p["name"], p["version"]) for p in tomllib.loads(lock.decode())["package"] if "source" in p}
    assert {(p["name"], p["version"]) for p in manifest["packages"]} == locked
    for package in manifest["packages"]:
        for notice in package["notices"]:
            assert hashlib.sha256((notices / notice["file"]).read_bytes()).hexdigest() == notice["sha256"]
