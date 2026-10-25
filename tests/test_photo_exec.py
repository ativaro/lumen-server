"""Shared image codecs also run inside the stricter document-reader budget."""

import subprocess
import sys


def test_codec_respects_lower_inherited_memory_limit(tmp_path):
    (tmp_path / 'input.ppm').write_bytes(b'P6\n1 1\n255\n\xff\xff\xff')
    script = r"""
import resource, sys
from pathlib import Path
from server.photo_exec import run_codec
resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
root = Path(sys.argv[1])
run_codec(['/usr/bin/convert', str(root / 'input.ppm'), str(root / 'output.png')], root, 10)
assert (root / 'output.png').read_bytes().startswith(b'\x89PNG')
"""
    subprocess.run([sys.executable, '-c', script, str(tmp_path)], check=True, timeout=15)
