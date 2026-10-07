"""Build input only; source, vendored licenses and build recipe stay attributable."""

import hashlib
import io
import tarfile
from urllib.request import urlopen
from voice_model import SOURCE_URL, SOURCE_HASH

with urlopen(SOURCE_URL, timeout=180) as response:
    data = response.read(64 * 1024**2)
if hashlib.sha256(data).hexdigest() != SOURCE_HASH:
    raise SystemExit("Voice source checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(data)) as source:
    source.extractall("/build", filter="data")
