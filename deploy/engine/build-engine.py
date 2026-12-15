"""Verify and unpack the unmodified OpenCode release for both Lumen images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import urllib.request


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify(path, sha, size=None):
    if (path.is_symlink() or not path.is_file() or (size is not None and path.stat().st_size != size)
            or digest(path) != sha):
        raise ValueError(f"Unexpected file, length or digest: {path.name}")


def notices(folder, pin):
    path = folder / "manifest.json"
    release = pin["release"]
    verify(path, release["manifest_sha256"])
    data = json.loads(path.read_bytes())
    if (data["source_commit"] != pin["commit"] or data["version"] != pin["version"]
            or data["bun_lock_sha256"] != pin["files"]["bun.lock"]
            or data["runtime"]["OpenCode-LICENSE"]["sha256"] != pin["files"]["LICENSE"]):
        raise ValueError("Different upstream source or notice inventory")
    texts = list(data["runtime"].values())
    for package in data["packages"]:
        if not package["notices"]:
            raise ValueError("Missing notice")
        texts.extend(package["notices"])
    for item in texts:
        name = item["file"]
        if name != item["sha256"] + ".txt" or Path(name).name != name:
            raise ValueError("Unexpected notice filename")
        verify(folder / name, item["sha256"])
    return data


def unpack(archive, binary, release):
    verify(archive, release["archive_sha256"], release["archive_bytes"])
    with tarfile.open(archive, "r:gz") as bundle:
        member = bundle.next()
        if (not member or member.name != "opencode" or not member.isreg()
                or member.size != release["binary_bytes"]):
            raise ValueError("Unexpected executable")
        with bundle.extractfile(member) as src, binary.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if bundle.next() is not None:
            raise ValueError("Unexpected archive entry")
    verify(binary, release["binary_sha256"], release["binary_bytes"])


def build(work, output, archive, folder):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Only Linux x64 is qualified by this recipe")
    assets = Path(__file__).resolve().parent
    pin = json.loads((assets / "upstream.json").read_bytes())
    version = pin["version"]
    release = pin["release"]
    inventory = notices(folder, pin)
    name = "opencode-linux-x64-baseline.tar.gz"
    url = f"https://github.com/anomalyco/opencode/releases/download/v{version}/{name}"
    work.mkdir(mode=0o700)
    if archive is None:
        archive = work / name
        with urllib.request.urlopen(url, timeout=120) as response, archive.open("xb") as dst:
            if not response.geturl().startswith("https://"):
                raise ValueError("Expected HTTPS")
            remaining = release["archive_bytes"]
            while chunk := response.read(1024 * 1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Oversized archive")
                dst.write(chunk)
    binary = work / "opencode"
    unpack(archive, binary, release)
    binary.chmod(0o755)
    for subdir in ("home", "tmp"):
        (work / subdir).mkdir(mode=0o700)
    env = {"PATH": os.defpath, "HOME": str(work / "home"), "TMPDIR": str(work / "tmp"),
           "OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_MODELS_FETCH": "true"}
    actual = subprocess.check_output([str(binary), "--version"], env=env, cwd=work, text=True, timeout=20)
    if actual.strip() != f"opencode v{version}":
        raise ValueError("Unexpected engine version")
    output.mkdir(mode=0o755)
    shutil.copy2(binary, output / "opencode")
    verify(output / "opencode", release["binary_sha256"], release["binary_bytes"])
    sdk, = (p for p in inventory["packages"] if p["name"] == "@modelcontextprotocol/sdk")
    shutil.copyfile(folder / inventory["runtime"]["OpenCode-LICENSE"]["file"], output / "OpenCode-MIT.txt")
    shutil.copyfile(folder / sdk["notices"][0]["file"], output / "MCP-SDK-MIT.txt")
    receipt = {**release, "version": version, "target": "linux-x64-baseline", "source_commit": pin["commit"],
               "archive_url": url, "recipe_sha256": digest(Path(__file__)), "runtime_installation": False,
               "lock_sdk_version": sdk["version"], "bun_lock_sha256": inventory["bun_lock_sha256"]}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archive", type=Path, help="Use only this local release archive")
    parser.add_argument("--notices", type=Path, required=True)
    args = parser.parse_args()
    build(args.work.absolute(), args.output.absolute(), args.archive, args.notices)
