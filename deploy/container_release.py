#!/usr/bin/env python3
"""Create a small source-free installation package for fixed container images."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
DB = "postgres:18.3-bookworm@sha256:80630f83606d8db77d30b3851b16a9f78be2d0d4dda6f7b82a1fdca5ebe3acba"
REST = "restic/rest-server:0.14.0@sha256:d2aff06f47eb38637dff580c3e6bce4af98f386c396a25d32eb6727ec96214a5"


def pack(destination, images, revision):
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("A fixed source revision is required")
    if set(images) != {"api", "web", "db", "rest", "code_runtime"} or any(
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[a-f0-9]{64}", v) for v in images.values()
    ):
        raise ValueError("All images must use immutable SHA-256 digests")
    destination = Path(destination)
    destination.mkdir(mode=0o700, exist_ok=False)
    files = {
        name: (ROOT / "deploy/container" / name).read_bytes()
        for name in ("compose.yaml", "lumen", "README.md")
    }
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        files[name] = (ROOT / name).read_bytes()
    files["images.env"] = "".join(
        "LUMEN_" + name.upper() + "_IMAGE=" + image + "\n" for name, image in images.items()
    ).encode()
    manifest = dict(
        format=1,
        revision=revision,
        images=images,
        files={name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    )
    files["release.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    archive = destination / ("lumen-server-" + revision[:12] + ".tar.gz")
    with tarfile.open(archive, "w:gz") as output:
        for name, data in files.items():
            info = tarfile.TarInfo("lumen-server/" + name)
            info.size = len(data)
            info.mode = 0o755 if name == "lumen" else 0o644
            output.addfile(info, io.BytesIO(data))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    (destination / "SHA256SUMS").write_text(checksum + "  " + archive.name + "\n")
    (destination / "release.json").write_bytes(files["release.json"])
    return dict(archive=str(archive), sha256=checksum, revision=revision, files=len(files))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    p.add_argument("--api-image", required=True)
    p.add_argument("--web-image", required=True)
    p.add_argument("--code-runtime-image", required=True)
    a = p.parse_args()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip():
        p.error("Commit the scoped source before packaging")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(json.dumps(pack(a.output, dict(api=a.api_image, web=a.web_image, code_runtime=a.code_runtime_image, db=DB, rest=REST), revision)))


if __name__ == "__main__":
    main()
