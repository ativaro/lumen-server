"""The private native process boundary fails closed before invoking a codec."""
import os
from pathlib import Path
import subprocess
import sys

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


def test_codec_program_keeps_a_lower_inherited_memory_limit(tmp_path):
    """A codec program behind `isolate` also runs inside a starter's stricter budget (the document reader's)."""
    (tmp_path / 'input.ppm').write_bytes(b'P6\n1 1\n255\n\xff\xff\xff')
    script = r"""
import json, os, resource, subprocess, sys
root, binary = sys.argv[1:]
resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
spec = dict(root=root, binary='/usr/bin/convert', env={'HOME': root, 'LANG': 'C.UTF-8'}, parent=os.getpid(), chdir=True,
            argv=['/usr/bin/convert', 'ppm:' + root + '/input.ppm', 'png:' + root + '/output.png'],
            limits=dict(memory=2 << 30, file=512 << 20, cpu=60))
subprocess.run([binary, 'isolate', json.dumps(spec)], check=True, timeout=10)
assert open(root + '/output.png', 'rb').read().startswith(b'\x89PNG')
"""
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    subprocess.run([sys.executable, '-c', script, str(tmp_path), binary], check=True, timeout=15)
