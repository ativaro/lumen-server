"""The image build survives a broken model download and says what went wrong."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
from fetch_photo_models import download  # noqa: E402

BODY = bytes(range(256)) * 40


@pytest.fixture
def source():
    """A local server: `/cuts` ends the first answer halfway and honours Range, `/page` sends HTML."""
    ranges = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked = self.headers.get("Range")
            ranges.append(asked)
            start = int(asked.removeprefix("bytes=").rstrip("-")) if asked else 0
            body = b"<html>Quota exceeded</html>" if self.path == "/page" else BODY[start:]
            self.send_response(206 if asked else 200)
            self.send_header("Content-Type", "text/html" if self.path == "/page" else "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[: len(body) // 2] if len(ranges) == 1 and self.path == "/cuts" else body)
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", ranges
    server.shutdown()
    server.server_close()


def test_a_cut_transfer_continues_where_it_stopped(source, tmp_path):
    url, ranges = source
    target = tmp_path / "model"
    download(url + "/cuts", target, len(BODY), pause=lambda seconds: None)
    assert target.read_bytes() == BODY
    assert ranges == [None, f"bytes={len(BODY) // 2}-"]


def test_a_web_page_instead_of_the_file_is_named(source, tmp_path):
    url, ranges = source
    with pytest.raises(ValueError, match=r"0 of 10240 bytes from .*/page .*web page instead of the file"):
        download(url + "/page", tmp_path / "model", len(BODY), pause=lambda seconds: None)
    assert len(ranges) == 5
