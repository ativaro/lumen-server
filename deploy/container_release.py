#!/usr/bin/env python3
"""Create a small source-free installation package for fixed container images."""

import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
DB = "postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402"
REST = "rest-server:0.14.0-20261119@sha256:992bb9aeee4e05205b7a1bfbdb841520c7638c6848bbf4c47f387eec3b3e8020"


def validate(images, revision):
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("A fixed source revision is required")
    if set(images) != {"api", "web", "db", "rest", "code_runtime"} or any(
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[a-f0-9]{64}", v) for v in images.values()
    ):
        raise ValueError("All images must use immutable SHA-256 digests")


def rest_image(api_image):
    """The restic REST server is published next to the Lumen images: one registry, one login."""
    return api_image.rsplit("/", 1)[0] + "/" + REST


def pack(destination, images, revision, updater_image, release=None):
    validate(images, revision)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[a-f0-9]{64}", updater_image):
        raise ValueError("The updater image must use an immutable SHA-256 digest")
    destination = Path(destination)
    destination.mkdir(mode=0o700, exist_ok=False)
    files = {
        name: (ROOT / "deploy/container" / name).read_bytes()
        for name in ("compose.yaml", "lumen", "updates", "README.md")
    }
    files["README.md"] = files["README.md"].replace(b"../../docs/", b"docs/")
    files["docs/server-updates.md"] = (ROOT / "docs/server-updates.md").read_bytes()
    for folder in ("updater", "updater-tools"):
        for path in (ROOT / "licenses" / folder).rglob("*"):
            if path.is_file():
                files[str(path.relative_to(ROOT))] = path.read_bytes()
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        files[name] = (ROOT / name).read_bytes()
    files["images.env"] = "".join(
        "LUMEN_" + name.upper() + "_IMAGE=" + image + "\n" for name, image in images.items()
    ).encode()
    files["updater.image"] = (updater_image + "\n").encode()
    if release:
        # The signed release this package installs; the update service then knows what is running.
        files["installed-release.json"] = release.encode()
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
            info.mode = 0o755 if name in ("lumen", "updates") else 0o644
            output.addfile(info, io.BytesIO(data))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    (destination / "SHA256SUMS").write_text(checksum + "  " + archive.name + "\n")
    (destination / "release.json").write_bytes(files["release.json"])
    return dict(archive=str(archive), sha256=checksum, revision=revision, files=len(files))


def sign(images, revision, *, version, sequence, schema, expires, notes, signing_key):
    """Sign an image cohort; uploading to the private package registry is separate."""
    validate(images, revision)
    if not (0 < sequence < 2**63 and 0 < schema < 2**32 and expires > datetime.now(timezone.utc).timestamp()):
        raise ValueError("A positive sequence/schema and future expiry are required")
    if not (0 < len(version) <= 80 and len(notes) <= 8192):
        raise ValueError("Invalid release description")
    key = Path(signing_key)
    if not key.is_file() or key.is_symlink() or key.stat().st_mode & 0o077:
        raise ValueError("Use a private signing-key file (0600)")
    # Check Ed25519 before signing; another key algorithm is not an update trust anchor.
    public = subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"], stderr=subprocess.DEVNULL)
    if len(public) != 44 or public[:12] != bytes.fromhex("302a300506032b6570032100"):
        raise ValueError("An Ed25519 key is required")
    payload = json.dumps(dict(format=2, sequence=sequence, version=version, revision=revision, schema=schema, expires=expires, notes=notes, images=images), sort_keys=True).encode()
    with tempfile.TemporaryDirectory(prefix="lumen-channel-") as folder:
        path = Path(folder) / "payload"
        path.write_bytes(payload)
        signature = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(path)], stderr=subprocess.DEVNULL)
    return json.dumps(dict(payload=base64.b64encode(payload).decode(), signature=base64.b64encode(signature).decode())) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True)
    p.add_argument("--api-image", required=True)
    p.add_argument("--web-image", required=True)
    p.add_argument("--code-runtime-image", required=True)
    p.add_argument("--updater-image", required=True)
    p.add_argument("--version")
    p.add_argument("--sequence", type=int)
    p.add_argument("--schema", type=int)
    p.add_argument("--expires", type=int, help="UTC Unix time")
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--signing-key", type=Path)
    a = p.parse_args()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip():
        p.error("Commit the scoped source before packaging")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    images = dict(api=a.api_image, web=a.web_image, code_runtime=a.code_runtime_image, db=DB, rest=rest_image(a.api_image))
    signed = [a.version, a.sequence, a.schema, a.expires, a.notes_file, a.signing_key]
    if any(value is not None for value in signed) and not all(value is not None for value in signed):
        p.error("Signing requires version, sequence, schema, expires, notes-file and signing-key")
    release = None
    if a.signing_key:
        release = sign(images, revision, version=a.version, sequence=a.sequence, schema=a.schema, expires=a.expires, notes=a.notes_file.read_text(), signing_key=a.signing_key)
    result = pack(a.output, images, revision, a.updater_image, release)
    if release:
        (Path(a.output) / "release.json").write_text(release)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
