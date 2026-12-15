"""The open-source credits: CREDITS.md is public, true to what the images carry today, linked from README.md and
THIRD_PARTY_NOTICES.md, and served by the web image under /notices/ next to the license texts.

Plain asserts and the standard library only, so that it runs without the server's test dependencies."""
import hashlib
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
        "BiRefNet_lite", "Real-ESRGAN", "dlib", "MiniLM", "Whisper", "whisper.cpp", "WeSpeaker", "Qwen3-TTS", "llama.cpp",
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
    for file, name in (
        ("birefnet-lite.onnx", "BiRefNet_lite"), ("siglip2-vision.onnx", "SigLIP 2"), ("realesr.onnx", "Real-ESRGAN"),
    ):
        assert (file in catalog) == (name in credits), f"{name}: {file} and CREDITS.md disagree"


def test_the_retired_cutout_network_is_gone_from_the_product():
    """Its weights carry no license statement in their source; nothing of it may come back. The pattern is spelled
    with character classes so that this file does not match it itself."""
    retired = re.compile(r"u[2\u00b2][- ]?net|u-[2]-net|photo_edit_vendor/u[2]", re.I)
    suffixes = {".rs", ".py", ".md", ".toml", ".json", ".tsx", ".ts", ".sha256", ""}
    files = [ROOT / name for name in ("CREDITS.md", "THIRD_PARTY_NOTICES.md", "README.md", "rust/README.md")]
    for folder in ("rust/photo-ai", "rust/src", "deploy", "licenses/photo-edit", "tests", "docs", "web/src"):
        files += [p for p in (ROOT / folder).rglob("*") if p.is_file() and p.suffix in suffixes]
    hits = [str(p.relative_to(ROOT)) for p in files if retired.search(p.read_text(errors="ignore"))]
    assert not hits, hits
    vendor = ROOT / "deploy/photo_edit_vendor"
    assert sorted(p.name for p in vendor.iterdir() if p.name != "__pycache__") == ["srvgg_arch.py"]
    assert sorted(p.name for p in (ROOT / "licenses/photo-edit").iterdir()) == [
        "BiRefNet-LICENSE", "BiRefNet_lite-ONNX-model-card.md", "Real-ESRGAN-LICENSE"]


def test_the_cutout_models_own_license_text_is_kept_unchanged_and_named():
    """MIT asks for the notice and the text with every copy: the file of the authors' repository, byte for byte
    (commit 7982911c8eaf343995f73bf7d73f48a9a0e4fef6), and the notices and credits that lead to it."""
    text = (ROOT / "licenses/photo-edit/BiRefNet-LICENSE").read_bytes()
    assert hashlib.sha256(text).hexdigest() == "92a7089e0915fc32bc40067560b398f1e6a7a5958abd7d04eda393629a5acefb"
    assert text.startswith(b"MIT License\n\nCopyright (c) 2024 ZhengPeng\n")
    notices = NOTICES.read_text()
    for needle in ("licenses/photo-edit/BiRefNet-LICENSE", "Copyright (c) 2024 ZhengPeng",
                   "github.com/ZhengPeng7/BiRefNet at commit `7982911c8eaf343995f73bf7d73f48a9a0e4fef6`"):
        assert needle in notices, needle
    assert "github.com/ZhengPeng7/BiRefNet" in CREDITS.read_text()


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
    packages = [p for p in manifest["packages"] if "package_source" in p]
    assert len(manifest["packages"]) == 655
    assert len(packages) == 11
    assert all(p["license"] and p["notices"] for p in manifest["packages"])
    assert {p["name"] for p in packages if p["evidence"] == "sdk-reference"} == {
        "@anthropic-ai/claude-agent-sdk", "@anthropic-ai/claude-agent-sdk-linux-x64",
    }
    assert {(p["name"], p["version"]) for p in manifest["packages"] if p["name"] == "@modelcontextprotocol/sdk"} == {
        ("@modelcontextprotocol/sdk", "1.32.2"),
    }
    for package in manifest["packages"]:
        for notice in package["notices"]:
            path = ROOT / "licenses/opencode" / notice["file"]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == notice["sha256"]
    for package in packages:
        row = f"| {package['name']} | {package['version']} | {package['license'] or 'none declared'} |"
        assert row in notices and package["package_source"] in notices



if __name__ == "__main__":
    for name, function in list(globals().items()):
        if name.startswith("test_"):
            function()
            print("ok", name)
