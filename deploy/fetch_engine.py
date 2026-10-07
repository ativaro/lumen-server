"""Download one pinned upstream build and verify its release digest."""

import hashlib
import io
import platform
import tarfile
import urllib.request
from pathlib import Path

arch = {"x86_64": "x64", "aarch64": "arm64"}[platform.machine()]
digests = {
    "x64": "0f22479647226d1d2dd99595d20082ee7bda3870b62dc6a90b41efc1a71d7e9a",
    "arm64": "bbdb3f00c2c51e42e315525233151309724226a8776da8e9145e3b0fa3d5310f",
}
content = urllib.request.urlopen(
    f"https://github.com/anomalyco/opencode/releases/download/v1.18.34/opencode-linux-{arch}.tar.gz",
    timeout=180,
).read()
if hashlib.sha256(content).hexdigest() != digests[arch]:
    raise SystemExit("Engine checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(content)) as archive:
    member = next(m for m in archive.getmembers() if m.isfile() and Path(m.name).name == "opencode")
    Path("/usr/local/bin/opencode").write_bytes(archive.extractfile(member).read())
Path("/usr/local/bin/opencode").chmod(0o755)
