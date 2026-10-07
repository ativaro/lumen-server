import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import pytest

spec = importlib.util.spec_from_file_location(
    "lumen_releases", Path(__file__).resolve().parents[1] / "deploy/releases.py"
)
releases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(releases)


def test_signed_release_rejects_modified_payload_wrong_key_and_unsafe_path(tmp_path):
    key, public, data = (tmp_path / name for name in ("key", "public", "data"))
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)], check=True, capture_output=True
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public)], check=True, capture_output=True
    )
    payload = dict(format=1, revision="a" * 40, sha256="b" * 64, archive="lumen-server-" + "a" * 40 + ".tar")

    def sign(value):
        raw = json.dumps(value).encode()
        data.write_bytes(raw)
        sig = subprocess.check_output(
            ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(data)]
        )
        return dict(payload=base64.b64encode(raw).decode(), signature=base64.b64encode(sig).decode())

    envelope = sign(payload)
    result = releases.verify(json.dumps(envelope), public, "https://private.invalid/releases/channel.json")
    assert result["archive"].startswith("https://private.invalid/releases/lumen-server-")
    modified = {
        **envelope,
        "payload": base64.b64encode(json.dumps({**payload, "sha256": "c" * 64}).encode()).decode(),
    }
    with pytest.raises(ValueError):
        releases.verify(json.dumps(modified), public, "https://private.invalid/channel.json")
    with pytest.raises(ValueError):
        releases.verify(
            json.dumps(sign({**payload, "archive": "../bad.tar"})),
            public,
            "https://private.invalid/channel.json",
        )
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)], check=True, capture_output=True
    )
    with pytest.raises(ValueError):
        releases.verify(json.dumps(sign(payload)), public, "https://private.invalid/channel.json")
