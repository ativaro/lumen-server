"""Credential-free parser child; no macros, formula calculation or external resources."""
import io
from pathlib import Path
import resource
import sys

resource.setrlimit(resource.RLIMIT_AS, (384*1024**2, 384*1024**2))
resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
resource.setrlimit(resource.RLIMIT_FSIZE, (250000, 250000))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from office_text import extract, EXTENSIONS

try:
    suffix = '.'+sys.argv[1]
    if suffix not in EXTENSIONS:
        raise ValueError('Unsupported Office format')
    data = sys.stdin.buffer.read(64*1024**2+1)
    if len(data) > 64*1024**2:
        raise ValueError('Office byte limit')
    text, partial = extract(io.BytesIO(data), suffix, 60000)
    if partial or not text.strip():
        raise ValueError('Office text limit or missing text')
    sys.stdout.write(text)
except Exception:
    raise SystemExit(2)
