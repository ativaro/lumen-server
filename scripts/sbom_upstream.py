"""Inventory verified OpenCode upstream metadata without executing upstream scripts."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

REQUIRED = {
    "bun.lock",
    "LICENSE",
    "package.json",
    "packages/cli/package.json",
    "packages/cli/script/build.ts",
    "packages/cli/script/app-assets.ts",
    "packages/desktop/Cargo.lock",
    "packages/server/package.json",
}
LIMIT = 10 * 1024**2


def check_pin(root, pin):
    client = (root / "rust/shared/engine/src/v2.rs").read_text()
    version = re.search(r'^pub const V2_VERSION: &str = "([^"]+)";$', client, re.MULTILINE)
    if not version or pin["version"] != version[1]:
        raise ValueError("Upstream version does not match the shared client")
    if not re.fullmatch("[a-f0-9]{40}", pin["commit"]):
        raise ValueError("Expected an exact upstream commit")


def collect(pin, source, dest):
    """Validate every byte before writing the snapshot. Offline inputs never fall back to HTTP."""
    if not REQUIRED.issubset(pin["files"]):
        raise ValueError("Missing required OpenCode metadata")
    inputs = {}
    remaining = LIMIT
    for name, digest in pin["files"].items():
        if (
            not re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", name)
            or Path(name).as_posix() != name
            or ".." in Path(name).parts
        ):
            raise ValueError("Invalid metadata path")
        if source is None:
            url = "https://raw.githubusercontent.com/anomalyco/opencode/" + pin["commit"] + "/" + name
            stream = urllib.request.urlopen(url, timeout=30)
        else:
            stream = (source / name).open("rb")
        with stream:
            raw = stream.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0 or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Invalid upstream metadata: {name}")
        if Path(name).name == "package.json" and json.loads(raw).get("version") != pin["version"]:
            raise ValueError(f"Unexpected package version in {name}")
        inputs[name] = raw

    dest.mkdir(parents=True, exist_ok=False)
    for name, raw in inputs.items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    manifest = dict(tag="v" + pin["version"], commit=pin["commit"], files=pin["files"])
    (dest / "provenance.json").write_text(json.dumps(manifest, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--syft", default=".runtime/syft/syft")
    parser.add_argument("--source", type=Path, help="Read only from an existing upstream metadata directory")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    pin = json.loads((root / "deploy/engine/upstream.json").read_text())
    check_pin(root, pin)
    target = root / ".runtime/image-sbom"
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        source = Path(tmp) / "opencode"
        collect(pin, args.source, source)
        outputs = {"cyclonedx-json": "opencode-upstream.cdx.json", "syft-json": "opencode-upstream.syft.json"}
        command = [args.syft, "scan", "dir:" + str(source), "-q"]
        for kind, name in outputs.items():
            command.extend(["-o", kind + "=" + str(Path(tmp) / name)])
        try:
            subprocess.run(command, check=True, env={**os.environ, "SYFT_CHECK_FOR_APP_UPDATE": "false"})
        except FileNotFoundError as exc:
            raise SystemExit(f"Syft missing at {args.syft}. Supply the verified scanner via --syft.") from exc
        for kind, name in outputs.items():
            data = json.loads((Path(tmp) / name).read_bytes())
            key = "components" if kind == "cyclonedx-json" else "artifacts"
            if not isinstance(data, dict) or not isinstance(data.get(key), list) or not data[key]:
                raise ValueError(f"Empty or invalid scanner output: {name}")
        for name in outputs.values():
            (Path(tmp) / name).replace(target / name)
        provenance = root / ".runtime/opencode-source-inventory/provenance.json"
        provenance.parent.mkdir(parents=True, exist_ok=True)
        (source / "provenance.json").replace(provenance)


if __name__ == "__main__":
    main()
