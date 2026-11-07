"""The private native process boundary fails closed before invoking a codec."""
import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("case", ["parent", "mode", "mime", "link", "fifo"])
def test_native_codec_rejects_invalid_invocations(tmp_path, case):
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    source = tmp_path / "original"
    if case == "link":
        target = tmp_path / "source"
        target.write_bytes(b"synthetic")
        source.symlink_to(target)
    elif case == "fifo":
        os.mkfifo(source)
    else:
        source.write_bytes(b"synthetic")
    result = subprocess.run(
        [binary, "photo-codec", str(tmp_path), "0" if case == "parent" else str(os.getpid()),
         "unknown" if case == "mode" else "preview",
         "text/plain" if case == "mime" else "image/png"],
        capture_output=True, timeout=3, env={},
    )
    assert result.returncode == 125 and result.stdout == b"" and result.stderr == b""
    assert sorted(p.name for p in tmp_path.iterdir()) == (["original", "source"] if case == "link" else ["original"])
