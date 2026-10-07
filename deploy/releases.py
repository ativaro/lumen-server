#!/usr/bin/env python3
"""Signed private release manifests. Trust the public key through a separate channel."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def check_key(path, public=False):
    args = ["openssl", "pkey", "-in", str(path), "-pubout", "-outform", "DER"]
    if public:
        args.append("-pubin")
    result = subprocess.run(args, capture_output=True, timeout=10)
    # RFC 8410 SubjectPublicKeyInfo: Ed25519 OID and one 32-byte public key.
    if (
        result.returncode
        or len(result.stdout) != 44
        or not result.stdout.startswith(bytes.fromhex("302a300506032b6570032100"))
    ):
        raise ValueError("Use an Ed25519 release key")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise ValueError("Release channel redirects are not permitted")


def inspect_channel(url, public_key, token=""):
    address = urlsplit(url)
    if (
        address.scheme != "https"
        or not address.hostname
        or address.username
        or address.password
        or address.fragment
    ):
        raise ValueError("Use a plain HTTPS release manifest address")
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token} if token else {})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        envelope = response.read(65537)
    if len(envelope) > 65536:
        raise ValueError("Manifest too large")
    return verify(envelope, public_key, url)


def verify(envelope, public_key, url):
    check_key(public_key, public=True)
    signed = json.loads(envelope)
    payload = base64.b64decode(signed["payload"], validate=True)
    signature = base64.b64decode(signed["signature"], validate=True)
    if len(payload) > 16384 or len(signature) != 64:
        raise ValueError("Invalid release signature envelope")
    with tempfile.TemporaryDirectory(prefix="lumen-release-") as tmp:
        data, sig = Path(tmp) / "manifest", Path(tmp) / "signature"
        data.write_bytes(payload)
        sig.write_bytes(signature)
        result = subprocess.run(
            [
                "openssl",
                "pkeyutl",
                "-verify",
                "-pubin",
                "-inkey",
                str(public_key),
                "-rawin",
                "-in",
                str(data),
                "-sigfile",
                str(sig),
            ],
            capture_output=True,
            timeout=10,
        )
    if result.returncode:
        raise ValueError("Release signature does not match the trusted public key")
    release = json.loads(payload)
    if (
        release.get("format") != 1
        or not re.fullmatch("[0-9a-f]{40}", release.get("revision", ""))
        or not re.fullmatch("[0-9a-f]{64}", release.get("sha256", ""))
        or not re.fullmatch(r"lumen-server-[0-9a-f]{40}\.tar", release.get("archive", ""))
    ):
        raise ValueError("Unsupported release manifest")
    return {**release, "archive": urljoin(url, release["archive"])}


def publish_files(destination, signing_key):
    """Create private local release files; publishing them is a separate operation."""
    key = Path(signing_key).resolve(strict=True)
    if not key.is_file() or key.stat().st_mode & 0o077:
        raise ValueError("Signing key must be a private regular file (0600)")
    check_key(key)
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip():
        raise ValueError("Commit source changes before creating a release")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = destination / ("lumen-server-" + revision + ".tar")
    with archive.open("xb") as output:
        subprocess.run(["git", "archive", "HEAD"], cwd=ROOT, stdout=output, check=True)
    with archive.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    payload = json.dumps(
        dict(format=1, revision=revision, sha256=checksum, archive=archive.name), sort_keys=True
    ).encode()
    with tempfile.TemporaryDirectory(prefix="lumen-sign-") as tmp:
        data = Path(tmp) / "manifest"
        data.write_bytes(payload)
        signature = subprocess.check_output(
            ["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(data)], timeout=10
        )
    if len(signature) != 64:
        raise ValueError("Use an Ed25519 signing key")
    envelope = dict(
        payload=base64.b64encode(payload).decode(), signature=base64.b64encode(signature).decode()
    )
    (destination / "channel.json").write_text(json.dumps(envelope) + "\n")
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    pack = commands.add_parser("pack")
    pack.add_argument("--output", required=True)
    pack.add_argument("--signing-key", required=True)
    check = commands.add_parser("inspect")
    check.add_argument("--url", required=True)
    check.add_argument("--public-key", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if args.operation == "pack":
        print(publish_files(args.output, args.signing_key))
    else:
        print(
            json.dumps(inspect_channel(args.url, args.public_key, os.environ.get("LUMEN_DOWNLOAD_TOKEN", "")))
        )


if __name__ == "__main__":
    main()
