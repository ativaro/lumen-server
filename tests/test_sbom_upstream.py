"""The upstream inventory only consumes verified metadata, never package code."""

import hashlib
import json
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
script = runpy.run_path(str(ROOT / "scripts/sbom_upstream.py"))
VERSION = json.loads((ROOT / "deploy/engine/upstream.json").read_bytes())["version"]


def fixture(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    pin = {"version": VERSION, "commit": "a" * 40, "files": {}}
    for name in script["REQUIRED"]:
        file = source / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"version": VERSION}) if name.endswith("package.json") else "test")
        pin["files"][name] = hashlib.sha256(file.read_bytes()).hexdigest()
    return source, pin


def test_inventory_is_bound_to_the_shared_engine():
    pin = json.loads((ROOT / "deploy/engine/upstream.json").read_text())
    script["check_pin"](ROOT, pin)
    assert script["REQUIRED"] <= set(pin["files"])
    # What the license inventory and its license text say of the same release; the other files are only checked
    # where they are read (scripts/sbom_upstream.py).
    inventory = json.loads((ROOT / "licenses/opencode/manifest.json").read_text())
    assert (pin["version"], pin["commit"]) == (inventory["version"], inventory["source_commit"])
    license = hashlib.sha256((ROOT / "licenses/opencode/OpenCode-LICENSE").read_bytes()).hexdigest()
    assert [pin["files"][name] for name in ("bun.lock", "packages/desktop/Cargo.lock", "LICENSE")] == [
        inventory["bun_lock_sha256"], inventory["cargo_lock_sha256"], license]
    with pytest.raises(ValueError, match="version"):
        script["check_pin"](ROOT, dict(pin, version="1.18.34"))


def test_only_pinned_inputs_reach_the_inventory(tmp_path):
    source, pin = fixture(tmp_path)
    (source / "stale.json").write_text("{}")
    dest = tmp_path / "inventory"
    script["collect"](pin, source, dest)
    assert not (dest / "stale.json").exists()
    assert json.loads((dest / "provenance.json").read_text()) == {
        "tag": "v" + VERSION,
        "commit": pin["commit"],
        "files": pin["files"],
    }


@pytest.mark.parametrize("fault", ["changed", "missing", "wrong-cli", "unlisted", "escape", "too-large"])
def test_reject_incomplete_or_conflicting_inputs(tmp_path, fault):
    source, pin = fixture(tmp_path)
    dest = tmp_path / "inventory"
    if fault == "changed":
        (source / "bun.lock").write_text("unexpected")
    elif fault == "missing":
        (source / "LICENSE").unlink()
    elif fault == "wrong-cli":
        name = "packages/cli/package.json"
        (source / name).write_text('{"version":"1.18.34"}')
        pin["files"][name] = hashlib.sha256((source / name).read_bytes()).hexdigest()
    elif fault == "escape":
        pin["files"]["../unexpected"] = "0" * 64
    elif fault == "too-large":
        data = b"x" * script["LIMIT"]
        (source / "bun.lock").write_bytes(data)
        pin["files"]["bun.lock"] = hashlib.sha256(data).hexdigest()
    else:
        del pin["files"]["packages/cli/script/build.ts"]
    with pytest.raises((ValueError, FileNotFoundError)):
        script["collect"](pin, source, dest)
    assert not (dest / "provenance.json").exists()


@pytest.mark.parametrize("result", ["missing", "empty", "valid"])
def test_publish_only_after_both_scanner_outputs_are_present(tmp_path, monkeypatch, result):
    source, pin = fixture(tmp_path)
    engine = tmp_path / "deploy/engine"
    engine.mkdir(parents=True)
    (engine / "upstream.json").write_text(json.dumps(pin))
    client = tmp_path / "rust/shared/engine/src"
    client.mkdir(parents=True)
    (client / "v2.rs").write_text(f'pub const V2_VERSION: &str = "{VERSION}";')
    previous = tmp_path / ".runtime/image-sbom/opencode-upstream.cdx.json"
    previous.parent.mkdir(parents=True)
    previous.write_text("previous run")
    monkeypatch.setitem(script["main"].__globals__, "__file__", str(tmp_path / "scripts/sbom_upstream.py"))
    monkeypatch.setattr(
        "sys.argv", ["sbom_upstream.py", "--source", str(source), "--syft", str(tmp_path / "missing")]
    )
    provenance = tmp_path / ".runtime/opencode-source-inventory/provenance.json"

    def scan(command, *, check, env):
        assert check and env["SYFT_CHECK_FOR_APP_UPDATE"] == "false"
        assert command[1] == "scan"
        for flag in command[5::2]:
            kind, path = flag.split("=", 1)
            if kind == "cyclonedx-json":
                Path(path).write_text('{"components":[{"name":"fixture"}]}')
            else:
                Path(path).write_text(
                    '{"artifacts":[]}' if result == "empty" else '{"artifacts":[{"name":"fixture"}]}'
                )

    if result != "missing":
        monkeypatch.setattr("subprocess.run", scan)
    if result == "valid":
        script["main"]()
        assert json.loads(previous.read_text())["components"][0]["name"] == "fixture"
        assert json.loads(provenance.read_text())["files"] == pin["files"]
        return
    with pytest.raises(
        SystemExit if result == "missing" else ValueError, match="Syft missing|Empty or invalid"
    ):
        script["main"]()
    assert previous.read_text() == "previous run"
    assert not provenance.exists()


def test_release_matches_notices_and_runtime_version():
    pin = json.loads((ROOT / "deploy/engine/upstream.json").read_bytes())
    recipe = runpy.run_path(str(ROOT / "deploy/engine/build-engine.py"))
    folder = ROOT / "licenses/opencode"
    checked = recipe["notices"](folder, pin)
    assert checked["source_commit"] == pin["commit"]
    for field in ("commit", "version"):
        with pytest.raises(ValueError):
            recipe["notices"](folder, dict(pin, **{field: "wrong"}))
    with pytest.raises(ValueError):
        recipe["notices"](folder, dict(pin, release={"manifest_sha256": "0" * 64}))


@pytest.mark.parametrize("fault", ["missing", "length", "archive", "binary", "link", "extra", "valid"])
def test_only_exact_engine_artifact_is_extracted(tmp_path, fault):
    import io
    import tarfile
    recipe = runpy.run_path(str(ROOT / "deploy/engine/build-engine.py"))
    archive, binary = tmp_path / "package.tar.gz", tmp_path / "opencode"
    payload = b"synthetic bytes, never executed"
    with tarfile.open(archive, "w:gz") as file:
        entry = tarfile.TarInfo("opencode")
        entry.size = len(payload)
        if fault == "link":
            entry.type = tarfile.SYMTYPE
            entry.linkname = "other"
        file.addfile(entry, io.BytesIO(payload))
        if fault == "extra":
            file.addfile(tarfile.TarInfo("../not-extracted"))
    pin = {"archive_sha256": recipe["digest"](archive), "archive_bytes": archive.stat().st_size,
           "binary_sha256": hashlib.sha256(payload).hexdigest(), "binary_bytes": len(payload)}
    if fault == "missing":
        archive.unlink()
    elif fault == "length":
        pin["archive_bytes"] += 1
    elif fault in ("archive", "binary"):
        pin[fault + "_sha256"] = "0" * 64
    if fault == "valid":
        recipe["unpack"](archive, binary, pin)
        assert binary.read_bytes() == payload
    else:
        with pytest.raises(ValueError):
            recipe["unpack"](archive, binary, pin)
    assert not (tmp_path.parent / "not-extracted").exists()


def test_source_inventory_binds_the_release_and_all_non_dev_lock_entries():
    pin = json.loads((ROOT / "deploy/engine/upstream.json").read_bytes())
    bom = json.loads((ROOT / "sbom/source.cdx.json").read_bytes())
    components = {c["bom-ref"]: c for c in bom["components"]}
    engine = components["pkg:generic/opencode@" + pin["version"]]
    assert engine["hashes"] == [{"alg": "SHA-256", "content": pin["release"]["binary_sha256"]}]
    distribution, = [r for r in engine["externalReferences"] if r["type"] == "distribution"]
    assert distribution["hashes"] == [{"alg": "SHA-256", "content": pin["release"]["archive_sha256"]}]
    assert f'/v{pin["version"]}/' in distribution["url"]
    lock = json.loads((ROOT / "web/package-lock.json").read_bytes())["packages"]
    for name, entry in lock.items():
        if name and not entry.get("dev"):
            assert name.rsplit("node_modules/", 1)[-1] + "@" + entry["version"] in components
    graph = {d["ref"]: d["dependsOn"] for d in bom["dependencies"]}
    assert "tslib@2.9.1" in graph["rxjs@7.8.2"]
    assert "tslib@2.8.1" in graph["livekit-client@2.26.2"]


def test_every_tool_of_the_update_service_is_in_the_inventory():
    inventory = {c["bom-ref"] for c in json.loads((ROOT / "sbom/source.cdx.json").read_bytes())["components"]}
    for info in (ROOT / "deploy/updater-tools").glob("*/build-info.txt"):
        wanted = {f"pkg:golang/{p[1]}@{p[2]}" for p in map(str.split, info.read_text().splitlines()) if len(p) >= 3 and p[0] == "dep"}
        assert wanted <= inventory, (info.parent.name, "run scripts/sbom.py", sorted(wanted - inventory)[:5])
