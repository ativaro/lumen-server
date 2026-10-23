"""One supported format must work across selection, ingestion and preview."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest


SOURCE = Path(__file__).resolve().parents[1]
DECODER = os.environ.get("LUMEN_PHOTO_AI_PYTHON", "/usr/bin/python")


@pytest.mark.parametrize("extension,mime", [
    ("jpg", "image/jpeg"), ("png", "image/png"), ("gif", "image/gif"),
    ("bmp", "image/bmp"), ("tif", "image/tiff"), ("webp", "image/webp"),
    ("heic", "image/heic"), ("heif", "image/heif"), ("avif", "image/avif"),
    ("jxl", "image/jxl"), ("dng", "image/x-adobe-dng"),
    ("cr2", "image/x-canon-cr2"), ("cr3", "image/x-canon-cr3"),
    ("nef", "image/x-nikon-nef"), ("arw", "image/x-sony-arw"),
    ("raf", "image/x-fuji-raf"), ("orf", "image/x-olympus-orf"),
    ("rw2", "image/x-panasonic-rw2"), ("mp4", "video/mp4"),
    ("mov", "video/quicktime"), ("m4v", "video/mp4"),
    ("webm", "video/webm"), ("avi", "video/x-msvideo"), ("mkv", "video/x-matroska"),
])
def test_shared_format_registry(extension, mime):
    from server.photo_formats import FORMATS, normalize_mime, MIMES
    assert FORMATS["." + extension] == mime
    assert normalize_mime("Photo." + extension.upper(), "application/octet-stream") == mime
    assert mime in MIMES


@pytest.mark.parametrize("format,extension,mime", [
    ("JPEG", "jpg", "image/jpeg"), ("PNG", "png", "image/png"),
    ("GIF", "gif", "image/gif"), ("BMP", "bmp", "image/bmp"),
    ("TIFF", "tiff", "image/tiff"), ("WEBP", "webp", "image/webp"),
    ("HEIF", "heic", "image/heic"), ("AVIF", "avif", "image/avif"),
    ("JXL", "jxl", "image/jxl"),
])
def test_real_still_preview_preserves_original(tmp_path, format, extension, mime):
    directory = tmp_path / extension
    directory.mkdir()
    original = directory / "original"
    make = '''from PIL import Image
import pillow_heif,sys,subprocess
pillow_heif.register_heif_opener()
if sys.argv[2]=='JXL':
 Image.new('RGB',(96,64),(30,95,160)).save(sys.argv[1]+'.png',format='PNG')
 subprocess.run(['/usr/bin/cjxl',sys.argv[1]+'.png',sys.argv[1],'--num_threads=2'],check=True)
else:Image.new('RGB',(96,64),(30,95,160)).save(sys.argv[1],format=sys.argv[2])
'''
    subprocess.run([DECODER, "-c", make, str(original), format], check=True, capture_output=True)
    checksum = hashlib.sha256(original.read_bytes()).hexdigest()
    result = subprocess.run([DECODER, "-m", "server.photo_decode", str(directory),
                             str(os.getpid()), mime], cwd=SOURCE,
                            env={"LANG": "C.UTF-8", "OMP_NUM_THREADS": "1"},
                            capture_output=True, timeout=90)
    assert result.returncode == 0, result.stderr.decode()
    binary = SOURCE / 'media-tools/.test-lumen-media'
    result = subprocess.run([str(binary), str(original), str(directory)], capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout
    metadata = json.loads(result.stdout)
    assert (metadata["width"], metadata["height"]) == (96, 64)
    assert (directory / "preview.jpg").read_bytes().startswith(b"\xff\xd8")
    assert hashlib.sha256(original.read_bytes()).hexdigest() == checksum


def test_unsupported_name_is_not_silently_accepted():
    from server.photo_formats import normalize_mime
    assert normalize_mime("page.html", "text/html") is None
    assert normalize_mime("photo.heic", "text/html") is None
