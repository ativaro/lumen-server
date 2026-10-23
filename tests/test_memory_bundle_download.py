import hashlib
import io
import pytest
from deploy import fetch_memory_model as fetch


@pytest.mark.parametrize("content,error", [(b"ab", "Incomplete"), (b"abcd", "exceeds"), (b"bad", "checksum")])
def test_failed_download_preserves_existing_file(tmp_path, monkeypatch, content, error):
    path = tmp_path / "model.onnx"
    path.write_bytes(b"prior")
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(content))
    with pytest.raises(ValueError, match=error):
        fetch.download("https://example.invalid/pinned", path, hashlib.sha256(b"abc").hexdigest(), 3)
    assert path.read_bytes() == b"prior"
    assert not list(tmp_path.glob("*.download"))


def test_download_publishes_only_complete_verified_file(tmp_path, monkeypatch):
    path = tmp_path / "model.onnx"
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"abc"))
    fetch.download("https://example.invalid/pinned", path, hashlib.sha256(b"abc").hexdigest(), 3)
    assert path.read_bytes() == b"abc" and not list(tmp_path.glob("*.download"))


def test_unsupported_bundle_does_not_install_or_download(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "supported", lambda: False)

    def forbidden(*args, **kwargs):
        raise AssertionError("No setup on unsupported platform")

    monkeypatch.setattr(fetch, "install", forbidden)
    with pytest.raises(RuntimeError, match="AVX2 build host"):
        fetch.bundle(tmp_path / "bundle")
    assert not list((tmp_path / "bundle").iterdir())
