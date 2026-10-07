"""Fetch one hash-pinned source archive during the isolated image build."""

import hashlib
import io
import tarfile
from urllib.request import urlopen
from speech_model import SOURCE_URL, SOURCE_HASH

with urlopen(SOURCE_URL, timeout=180) as response:
    data = response.read(16 * 1024**2)
if hashlib.sha256(data).hexdigest() != SOURCE_HASH:
    raise SystemExit("Speech source checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(data)) as source:
    source.extractall("/build", filter="data")
