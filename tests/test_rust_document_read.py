"""Native reader transport uses the real isolated document decoder."""
import hashlib
import io
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep

import pytest

from server.db import connection
from test_auth import account
from test_project_sync import paired
from test_reader_office import documents
from test_resource_text import pdf
from test_rust_api import rust_server as rust_server, auth
from test_compose_pdf_jobs import ready as ready
from test_desktop_app_tasks import environment as environment


def image_bytes():
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1000, 300), "white")
    ImageDraw.Draw(image).text((50, 80), "Invoice CHF 123.45", fill="black",
                              font=ImageFont.truetype("/usr/share/fonts/TTF/DejaVuSans.ttf", 48))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def reader(ready, monkeypatch, request):
    python = str(Path(sys.prefix) / "bin/python")
    monkeypatch.setattr(sys, "executable", python)
    monkeypatch.setenv("LUMEN_READER_PYTHON", python)
    monkeypatch.setenv("LUMEN_READER_WORKER", str(Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py"))
    native, device = paired(ready["owner"], ["drive"])
    rust = request.getfixturevalue("rust_server")
    return rust, native, device, ready


@pytest.mark.parametrize("format", ["docx", "docm", "xlsx", "xlsm", "pptx", "pptm", "odt", "ods", "odp", "pdf", "txt", "png"])
def test_bridge_reader_parity_without_persisting_original(reader, format):
    rust, native, _, _ = reader
    raw = (pdf() if format == "pdf" else image_bytes() if format == "png" else
           "Grüezi 漢字\n".encode() if format == "txt" else documents()[format])
    checksum = hashlib.sha256(raw).hexdigest()
    path = "/bridge/drive/documents/read?format=" + format
    expected = native.post(path, content=raw)
    assert expected.status_code == 200, expected.text
    actual = rust.post(path, headers=dict(native.headers), content=raw, timeout=30)
    assert actual.status_code == 200, actual.text
    assert actual.json() == expected.json()
    assert actual.headers["cache-control"] == "no-store"
    assert hashlib.sha256(raw).hexdigest() == checksum
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files").fetchone()["n"] == 0


def test_bridge_reader_authority_errors_and_unicode_pagination(reader):
    rust, native, device, ready = reader
    denied, _ = paired(ready["owner"], [])
    path = "/bridge/drive/documents/read"
    raw = ("漢字 ä\n" * 15000).encode()
    assert rust.post(path, params={"format": "txt"}, headers=dict(denied.headers), content=raw).status_code == 403
    assert rust.post(path, params={"format": "txt"}, headers=auth(account()[0]), content=raw).status_code == 401
    first = rust.post(path, params={"format": "txt"}, headers=dict(native.headers), content=raw, timeout=30).json()
    assert first["next_offset"] == 60000
    second = rust.post(path, params={"format": "txt", "offset": 60000}, headers=dict(native.headers), content=raw, timeout=30).json()
    assert first["text"] + second["text"] == raw.decode()
    assert second["next_offset"] is None
    for format, payload, code in (("pdf", pdf(password="test-only"), "password_required"), ("pdf", b"broken", "parse_failed")):
        result = rust.post(path, params={"format": format}, headers=dict(native.headers), content=payload, timeout=30)
        assert result.status_code == 422, result.text
        assert result.headers["x-lumen-document-error"] == code
    for params in ({"format": "../pdf"}, {"format": "pdf", "offset": -1}, {"format": "wav"}, {"format": "doc"}):
        response = rust.post(path, params=params, headers=dict(native.headers), content=b"bad")
        assert response.status_code == 422, response.text
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert rust.post(path, params={"format": "txt"}, headers=dict(native.headers), content=b"denied").status_code in (401, 403)


def test_bridge_reader_rechecks_revocation_after_real_decoder(ready, monkeypatch, request, tmp_path):
    python = str(Path(sys.prefix) / "bin/python")
    worker = Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py"
    entered, release = tmp_path / "entered", tmp_path / "release"
    barrier = tmp_path / "reader-barrier.py"
    barrier.write_text("import os,runpy,time\nfrom pathlib import Path\n"
                       "assert not any(k.startswith('LUMEN_') for k in os.environ)\n"
                       f"Path({str(entered)!r}).write_text('ready')\n"
                       f"while not Path({str(release)!r}).exists():time.sleep(.01)\n"
                       f"runpy.run_path({str(worker)!r},run_name='__main__')\n")
    monkeypatch.setenv("LUMEN_READER_PYTHON", python)
    monkeypatch.setenv("LUMEN_READER_WORKER", str(barrier))
    native, device = paired(ready["owner"], ["drive"])
    rust = request.getfixturevalue("rust_server")
    with ThreadPoolExecutor(max_workers=1) as threads:
        result = threads.submit(rust.post, "/bridge/drive/documents/read?format=txt",
                                headers=dict(native.headers), content=b"Private original", timeout=20)
        try:
            until = monotonic() + 5
            while not entered.exists() and monotonic() < until:
                sleep(.01)
            assert entered.exists(), "Decoder not started"
            with connection() as db:
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
        finally:
            release.touch()
        response = result.result(timeout=10)
    assert response.status_code in (401, 403), response.text
    assert "Private original" not in response.text


def test_bridge_reader_bounded_slots_and_process_death(ready, monkeypatch, request, tmp_path):
    worker = tmp_path / "reader-blocked.py"
    worker.write_text("import ctypes,os,signal,sys,time\nfrom pathlib import Path\n"
                      "assert ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0)==0\n"
                      "assert os.getppid()==int(sys.argv[7])\n"
                      "Path(sys.argv[4],'child').write_text(str(os.getpid()))\n"
                      "time.sleep(60)\n")
    monkeypatch.setenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python"))
    monkeypatch.setenv("LUMEN_READER_WORKER", str(worker))
    native, _ = paired(ready["owner"], ["drive"])
    rust = request.getfixturevalue("rust_server")
    path = "/bridge/drive/documents/read?format=txt"
    def alive(pid):
        stat = Path(f"/proc/{pid}/stat")
        return stat.exists() and stat.read_text().split()[2] != "Z"
    with ThreadPoolExecutor(max_workers=2) as threads:
        requests = [threads.submit(rust.post, path, headers=dict(native.headers), content=b"x", timeout=15) for _ in range(2)]
        until = monotonic() + 5
        while len(list(ready["scratch"].glob("lumen-rust-reader-*/child"))) < 2 and monotonic() < until:
            sleep(.01)
        children = [int(p.read_text()) for p in ready["scratch"].glob("lumen-rust-reader-*/child")]
        try:
            assert len(children) == 2
            response = rust.post(path, headers=dict(native.headers), content=b"x")
            assert response.status_code == 503, response.text
            rust.rust_restart()
            until = monotonic() + 3
            while any(alive(pid) for pid in children) and monotonic() < until:
                sleep(.01)
            assert not any(alive(pid) for pid in children), "Decoder outlived the native server"
        finally:
            for pid in children:
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass
        for result in requests:
            import httpx
            with pytest.raises(httpx.TransportError):
                result.result(timeout=5)
    original = Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py"
    worker.write_text(f"import runpy\nrunpy.run_path({str(original)!r},run_name='__main__')\n")
    orphan = ready["scratch"] / "lumen-rust-reader-foreign"
    orphan.mkdir()
    (orphan / "lease").write_text("unrelated")
    fifo = ready["scratch"] / "lumen-rust-reader-fifo"
    fifo.mkdir()
    os.mkfifo(fifo / "lease")
    try:
        response = rust.post(path, headers=dict(native.headers), content=b"After restart", timeout=20)
        assert response.status_code == 200, response.text
        assert response.json()["text"] == "After restart"
        assert set(ready["scratch"].iterdir()) == {orphan, fifo}
    finally:
        (orphan / "lease").unlink()
        orphan.rmdir()
        (fifo / "lease").unlink()
        fifo.rmdir()


def test_bridge_reader_stream_enforces_size_without_a_content_length(reader):
    rust, native, _, _ = reader
    block = b"x" * (2 * 1024**2)
    response = rust.post("/bridge/drive/documents/read?format=txt", headers=dict(native.headers),
                         content=(block for _ in range(257)), timeout=30)
    assert response.status_code == 413, response.text
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files").fetchone()["n"] == 0
