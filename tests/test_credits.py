"""The open-source credits: CREDITS.md is public, true to what the images carry today, linked from README.md and
THIRD_PARTY_NOTICES.md, and served by the web image under /notices/ next to the license texts.

Plain asserts and the standard library only, so that it runs without the server's test dependencies."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CREDITS = ROOT / "CREDITS.md"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"

# E-mail addresses do not belong in a public text.
INTERNAL = re.compile(r"@", re.I)


def test_the_credits_are_public_and_name_what_the_images_carry():
    text = CREDITS.read_text()
    assert text.startswith("# Open-source credits\n")
    assert text.isascii() and not INTERNAL.search(text), INTERNAL.search(text)
    for name in (
        "Real-ESRGAN", "dlib", "MiniLM", "Whisper", "whisper.cpp", "WeSpeaker", "Qwen3-TTS", "llama.cpp",
        "Debian", "Alpine", "PostgreSQL", "Caddy", "Tesseract", "ImageMagick", "LibRaw", "ONNX Runtime",
        "FFmpeg", "x264", "x265", "libheif", "OpenCode", "Bun", "GeoNames", "Natural Earth", "DM Sans", "Lucide",
    ):
        assert name in text, name
    for path in ("THIRD_PARTY_NOTICES.md", "licenses/SOURCE-OFFER.txt", "SECURITY.md"):
        assert path in text and (ROOT / path).is_file(), path


def test_the_photo_models_it_names_are_the_ones_the_photo_program_loads():
    """A model is named as shipped exactly while the photo program still loads its file; when a replacement lands,
    this goes red until the line is changed."""
    catalog = (ROOT / "rust/src/photo_catalog.rs").read_text()
    credits = CREDITS.read_text()
    for file, name in (("u2net.onnx", "U2-Net"), ("clip-image.onnx", "CLIP"), ("realesr.onnx", "Real-ESRGAN")):
        assert (file in catalog) == (name in credits), f"{name}: {file} and CREDITS.md disagree"


def test_the_readme_the_notices_and_the_web_image_lead_to_the_credits():
    readme = (ROOT / "README.md").read_text()
    assert any("CREDITS.md" in line and "THIRD_PARTY_NOTICES.md" in line for line in readme.splitlines())
    notices = NOTICES.read_text()
    assert "(CREDITS.md)" in notices and "desktop/CREDITS.md" not in notices
    web = (ROOT / "deploy/Dockerfile.web").read_text()
    assert web.count("COPY CREDITS.md /srv/notices/CREDITS.md\n") == 1
    assert web.index("COPY licenses /srv/notices\n") < web.index("COPY CREDITS.md /srv/notices/CREDITS.md\n")
    assert re.search(r"^!CREDITS\.md$", (ROOT / ".dockerignore").read_text(), re.M)


def test_the_notices_name_natural_earth_and_the_packages_without_a_license_text():
    notices = NOTICES.read_text()
    assert "Natural Earth" in notices and "public domain" in notices
    svg = (ROOT / "web/public/photos-world.svg").read_text()
    assert "Natural Earth" in svg[:400] and not INTERNAL.search(svg[:400]) and "world-110m" not in svg[:400]
    manifest = json.loads((ROOT / "licenses/opencode/manifest.json").read_text())
    bare = [p for p in manifest["packages"] if not p["notices"]]
    assert len(bare) == 9
    for package in bare:
        row = f"| {package['name']} | {package['version']} | {package['license'] or 'none declared'} |"
        assert row in notices, row


if __name__ == "__main__":
    for name, function in list(globals().items()):
        if name.startswith("test_"):
            function()
            print("ok", name)
