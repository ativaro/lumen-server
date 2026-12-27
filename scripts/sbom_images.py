"""Inventory actual Compose images, never containers/volumes or runtime credentials."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--syft", default="syft")
    parser.add_argument("--output", type=Path, default=ROOT / ".runtime/image-sbom")
    args = parser.parse_args()
    version = json.loads(output(args.syft, "version", "-o", "json"))
    if version["version"] != "1.54.0":
        raise SystemExit("Use the reviewed Syft 1.54.0 release.")
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "scanner": version["version"],
        "images": [],
        "scope": "Squashed Compose images only; no volumes or container runtime data. Published images contain no OpenCode: a running server loads it from its makers into its data folder. In an image built from source with it, embedded JavaScript in the pinned OpenCode/Bun binary is not fully identified; combine with source.cdx.json and upstream notices. Missing license metadata is not a license clearance.",
    }
    seen = {}
    for service in ("api", "worker", "web", "db", "rest"):
        container = output("docker", "compose", "ps", "-q", service)
        if not container or "\n" in container:
            raise SystemExit("Expected one running container for " + service)
        identity = output("docker", "inspect", "--format", "{{.Image}}", container)
        if identity in seen:
            seen[identity]["services"].append(service)
            continue
        report = args.output / (service + ".cdx.json")
        native = args.output / (service + ".syft.json")
        subprocess.run(
            [
                args.syft,
                "scan",
                "docker:" + identity,
                "--scope",
                "squashed",
                "-q",
                "-o",
                "cyclonedx-json=" + str(report),
                "-o",
                "syft-json=" + str(native),
            ],
            check=True,
            cwd=ROOT,
        )
        bom = json.loads(report.read_text())
        packages = bom.get("components", [])
        if not packages:
            raise SystemExit("Empty inventory for " + service)
        row = {
            "services": [service],
            "image_id": identity,
            "components": len(packages),
            "packages": len(json.loads(native.read_text())["artifacts"]),
            "reports": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (report, native)},
        }
        seen[identity] = row
        manifest["images"].append(row)
        print(service + ": " + str(len(packages)) + " components", flush=True)
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Image inventory saved to " + str(args.output))


if __name__ == "__main__":
    main()
