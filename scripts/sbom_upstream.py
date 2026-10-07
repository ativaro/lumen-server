"""Reproduce the conservative pinned OpenCode source inventory; never run upstream scripts."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request

COMMIT = "aec0b9a6d8898f68f923aaf08b7306d931fd9d76"
VERSION = "1.18.34"
FILES = (
    "bun.lock",
    "package.json",
    "packages/opencode/package.json",
    "packages/app/package.json",
    "packages/opencode/script/build.ts",
    "LICENSE",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--syft", default=".runtime/syft/syft")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if ("/v" + VERSION + "/") not in (root / "deploy/fetch_engine.py").read_text():
        raise SystemExit("Review the upstream commit after changing the engine version")
    source = root / ".runtime/opencode-source-inventory"
    source.mkdir(parents=True, exist_ok=True)
    manifest = dict(tag="v" + VERSION, commit=COMMIT, files={})
    for name in FILES:
        url = "https://raw.githubusercontent.com/anomalyco/opencode/" + COMMIT + "/" + name
        with urllib.request.urlopen(url, timeout=30) as response:
            raw = response.read(16 * 1024**2 + 1)
        if len(raw) > 16 * 1024**2:
            raise ValueError("Upstream metadata too large")
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        manifest["files"][name] = hashlib.sha256(raw).hexdigest()
    (source / "provenance.json").write_text(json.dumps(manifest, indent=2) + "\n")
    target = root / ".runtime/image-sbom"
    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            args.syft,
            "scan",
            "dir:" + str(source),
            "-q",
            "-o",
            "cyclonedx-json=" + str(target / "opencode-upstream.cdx.json"),
            "-o",
            "syft-json=" + str(target / "opencode-upstream.syft.json"),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
