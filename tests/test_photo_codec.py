"""The private native process boundary fails closed before invoking a codec."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

# Written by ImageMagick 7. Version 6, which the image ships, leaves colour profile and EXIF out of a HEIC it writes.
PHONE = Path("tests/fixtures/phone.heic")


@pytest.mark.parametrize("case", ["parent", "mode", "mime", "link", "fifo"])
def test_native_codec_rejects_invalid_invocations(tmp_path, case):
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    source = tmp_path / "original"
    if case == "link":
        target = tmp_path / "source"
        target.write_bytes(b"synthetic")
        source.symlink_to(target)
    elif case == "fifo":
        os.mkfifo(source)
    else:
        source.write_bytes(b"synthetic")
    result = subprocess.run(
        [binary, "photo-codec", str(tmp_path), "0" if case == "parent" else str(os.getpid()),
         "unknown" if case == "mode" else "preview",
         "text/plain" if case == "mime" else "image/png"],
        capture_output=True, timeout=3, env={},
    )
    assert result.returncode == 125 and result.stdout == b"" and result.stderr == b""
    assert sorted(p.name for p in tmp_path.iterdir()) == (["original", "source"] if case == "link" else ["original"])


def test_codec_program_keeps_a_lower_inherited_memory_limit(tmp_path):
    """A codec program behind `isolate` also runs inside a starter's stricter budget (the document reader's)."""
    (tmp_path / 'input.ppm').write_bytes(b'P6\n1 1\n255\n\xff\xff\xff')
    script = r"""
import json, os, resource, subprocess, sys
root, binary = sys.argv[1:]
resource.setrlimit(resource.RLIMIT_AS, (1536 * 1024**2, 1536 * 1024**2))
spec = dict(root=root, binary='/usr/bin/convert', env={'HOME': root, 'LANG': 'C.UTF-8'}, parent=os.getpid(), chdir=True,
            argv=['/usr/bin/convert', 'ppm:' + root + '/input.ppm', 'png:' + root + '/output.png'],
            limits=dict(memory=2 << 30, file=512 << 20, cpu=60))
subprocess.run([binary, 'isolate', json.dumps(spec)], check=True, timeout=10)
assert open(root + '/output.png', 'rb').read().startswith(b'\x89PNG')
"""
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    subprocess.run([sys.executable, '-c', script, str(tmp_path), binary], check=True, timeout=15)


def test_analysis_program_runs_behind_isolate(tmp_path):
    """The photo analysis is a program of its own that reads only its models and library and writes only its job
    folder, within the analysis budget; what it prints is the result."""
    import json
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    job, models, program = tmp_path / "job", tmp_path / "models", tmp_path / "analysis"
    job.mkdir()
    models.mkdir()
    (job / "original").write_bytes(Path("tests/fixtures/photo-ocr.png").read_bytes())
    (models / "marker").write_text("model")
    program.write_text(r"""#!/bin/sh
outside=denied; cat /etc/passwd > /dev/null 2>&1 && outside=readable
write=denied; touch "$3/new" 2> /dev/null && write=allowed
raster=missing; [ -s "$2/analysis-source.png" ] && raster=present
printf '{"arguments": "%s", "outside": "%s", "models_writable": "%s", "model": "%s", "raster": "%s", "memory": "%s", "cpu": "%s", "runtime": "%s", "telemetry_off": "%s"}' \
    "$1" "$outside" "$write" "$(cat "$3/marker")" "$raster" "$(ulimit -v)" "$(ulimit -t)" "$LUMEN_ONNX_RUNTIME" "$ORT_DISABLE_TELEMETRY"
""")
    program.chmod(0o700)
    env = {"LUMEN_PHOTO_BIN": "/usr/bin/true", "LUMEN_PHOTO_AI_BIN": str(program), "LUMEN_PHOTO_MODELS": str(models),
           "LUMEN_ONNX_RUNTIME": str(models / "marker")}
    result = subprocess.run([binary, "photo-codec", str(job), str(os.getpid()), "analysis", "image/png"],
                            capture_output=True, timeout=30, env=env)
    lines = result.stdout.decode().splitlines()
    assert result.returncode == 0 and lines[:2] == ["analysis_source", "analysis"], (result.returncode, lines)
    assert json.loads(lines[2].removeprefix("result:")) == {
        "arguments": "analysis", "outside": "denied", "models_writable": "denied", "model": "model", "raster": "present",
        "memory": str(6 * 1024 * 1024), "cpu": "150", "runtime": str(models / "marker"), "telemetry_off": "1"}
    # Without the program or its library the codec refuses before any step.
    for missing in ("LUMEN_PHOTO_AI_BIN", "LUMEN_ONNX_RUNTIME"):
        partial = {key: value for key, value in env.items() if key != missing}
        again = subprocess.run([binary, "photo-codec", str(job), str(os.getpid()), "analysis", "image/png"],
                               capture_output=True, timeout=30, env=partial)
        assert again.returncode == 125 and again.stdout == b""


def test_edit_model_runs_behind_isolate(tmp_path):
    """Cutout, upscale and restore come from the same program: it reads the editing models and the library,
    writes `variant.png` into its job folder within the model budget, and its JSON line is `model.json`."""
    import json
    binary = os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend")
    job, models, program = tmp_path / "job", tmp_path / "models", tmp_path / "edit"
    job.mkdir()
    models.mkdir()
    (job / "original").write_bytes(Path("tests/fixtures/photo-ocr.png").read_bytes())
    (job / "recipe.json").write_text('{"operation": "cutout"}')
    (models / "marker").write_text("model")
    program.write_text(r"""#!/bin/sh
outside=denied; cat /etc/passwd > /dev/null 2>&1 && outside=readable
write=denied; touch "$3/new" 2> /dev/null && write=allowed
cp "$2/edit-source.png" "$2/variant.png"
printf '{"arguments": "%s", "recipe": %s, "outside": "%s", "models_writable": "%s", "model": "%s", "memory": "%s", "cpu": "%s", "runtime": "%s", "telemetry_off": "%s"}' \
    "$1" "$(cat "$2/recipe.json")" "$outside" "$write" "$(cat "$3/marker")" "$(ulimit -v)" "$(ulimit -t)" "$LUMEN_ONNX_RUNTIME" "$ORT_DISABLE_TELEMETRY"
""")
    program.chmod(0o700)
    env = {"LUMEN_PHOTO_BIN": "/usr/bin/true", "LUMEN_PHOTO_AI_BIN": str(program),
           "LUMEN_PHOTO_EDIT_MODELS": str(models), "LUMEN_ONNX_RUNTIME": str(models / "marker")}
    result = subprocess.run([binary, "photo-codec", str(job), str(os.getpid()), "enhanced", "image/png"],
                            capture_output=True, timeout=30, env=env)
    # The stand-in renderer reports nothing, which ends the run after the model step (15).
    assert result.stdout.decode().splitlines() == ["edit_source", "model", "render"] and result.returncode == 15
    assert json.loads((job / "model.json").read_text()) == {
        "arguments": "edit", "recipe": {"operation": "cutout"}, "outside": "denied", "models_writable": "denied",
        "model": "model", "memory": str(6 * 1024 * 1024), "cpu": "900", "runtime": str(models / "marker"),
        "telemetry_off": "1"}
    assert (job / "variant.png").read_bytes() == (job / "edit-source.png").read_bytes()
    assert (job / "applied-recipe.json").exists() and not (job / "recipe.json").exists()
    # Without the program, its library or the models the codec refuses before any step.
    for missing in ("LUMEN_PHOTO_AI_BIN", "LUMEN_ONNX_RUNTIME", "LUMEN_PHOTO_EDIT_MODELS"):
        partial = {key: value for key, value in env.items() if key != missing}
        again = subprocess.run([binary, "photo-codec", str(job), str(os.getpid()), "enhanced", "image/png"],
                               capture_output=True, timeout=30, env=partial)
        assert again.returncode == 125 and again.stdout == b""


def test_jpeg_preview_delivers_upright_webp_without_intermediate_rasters(tmp_path):
    import json
    from PIL import Image
    from photo_fixtures import codec
    image = Image.new("RGB", (4000, 3000), "navy")
    exif = Image.Exif()
    exif[274] = 6
    image.save(tmp_path / "original", "JPEG", exif=exif)
    result = codec(tmp_path, "preview", "image/jpeg")
    assert result.returncode == 0, result.stdout
    data = json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("result:")))
    assert (data["width"], data["height"], data["format"]) == (3000, 4000, "jpeg")
    assert data["comparison_version"] == 1 and data["comparison_hash"] == ""
    for name, edge in (("thumbnail", 320), ("preview", 2048)):
        with Image.open(tmp_path / (name + ".webp")) as delivered:
            assert delivered.size == (edge * 3 // 4, edge) and delivered.format == "WEBP"
    assert not list(tmp_path.glob("*.png")) and not list(tmp_path.glob("*.jpg"))


@pytest.mark.parametrize("mime,mode", [
    ("image/jpeg", "RGB"), ("image/jpeg", "L"), ("image/heic", "RGB"), ("image/heif", "RGB"),
])
def test_profiled_phone_previews_use_one_colour_managed_render(tmp_path, mime, mode):
    import io
    from PIL import Image, ImageCms
    import json
    from photo_fixtures import codec

    original = tmp_path / "original"
    image = Image.new(mode, (96, 64), (45, 150, 204) if mode == "RGB" else 120)
    if mime == "image/jpeg":
        profile = Path("/usr/share/ghostscript/iccprofiles", "a98.icc" if mode == "RGB" else "sgray.icc").read_bytes()
        image.save(original, "JPEG", icc_profile=profile)
    else:
        original.write_bytes(PHONE.read_bytes())
    before = original.read_bytes()
    if mime != "image/jpeg":  # Its profile: sRGB with red and blue swapped.
        box = before.index(b"colrprof") - 4
        profile = before[box + 12:box + int.from_bytes(before[box:box + 4], "big")]
    expected = ImageCms.profileToProfile(image, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                                         ImageCms.createProfile("sRGB"), outputMode="RGB").getpixel((48, 32))
    result = codec(tmp_path, "preview", mime)
    assert result.returncode == 0, result.stdout
    assert not list(tmp_path.glob("*.jpg")) and not list(tmp_path.glob("*.png"))
    assert original.read_bytes() == before
    data = json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("result:")))
    assert (data["width"], data["height"]) == (96, 64)
    assert data["format"] == ("jpeg" if mime == "image/jpeg" else "heif")
    assert data["comparison_version"] == 1
    for kind in ("preview", "thumbnail"):
        with Image.open(tmp_path / (kind + ".webp")) as delivered:
            assert delivered.size == (96, 64) and delivered.format == "WEBP"
            assert not delivered.info.get("icc_profile")
            # Allow codec rounding but catch a missing transform (red 45 instead of 0, grey 120 instead of 139).
            assert max(abs(a - b) for a, b in zip(delivered.getpixel((48, 32)), expected)) <= 6


# 6000 wide: a quarter-size decode would end below 2048. A HEIC is decoded whole: here only the resize filter counts.
@pytest.mark.parametrize("size,mime", [((6000, 4000), "image/jpeg"), ((4032, 3024), "image/heic")])
def test_the_one_pass_preview_keeps_fine_detail(tmp_path, size, mime):
    import io
    from PIL import Image, ImageChops, ImageStat
    from photo_fixtures import codec

    def detail(picture):
        grey = picture.convert("L")
        return ImageStat.Stat(ImageChops.difference(grey, ImageChops.offset(grey, 1, 0))).mean[0]

    fine = Image.effect_noise((size[0] // 3, size[1] // 3), 48).resize(size, Image.Resampling.BICUBIC).convert("RGB")
    original = tmp_path / "original"
    if mime == "image/jpeg":
        fine.save(original, "JPEG", quality=95)
    else:
        contents = io.BytesIO()
        fine.save(contents, "PNG")
        subprocess.run(["/usr/bin/convert", "-limit", "thread", "1", "png:-", "heic:" + str(original)],
                       input=contents.getvalue(), check=True, capture_output=True)
    result = codec(tmp_path, "preview", mime)
    assert result.returncode == 0, result.stdout
    with Image.open(tmp_path / "preview.webp") as delivered:
        reference = io.BytesIO()
        fine.resize(delivered.size, Image.Resampling.LANCZOS).save(reference, "WEBP", quality=84, method=4)
        assert detail(delivered) >= 0.9 * detail(Image.open(reference))


@pytest.mark.parametrize("turns", [(1, 6), (6, 1)])
def test_two_orientations_in_one_jpeg_do_not_squash_the_preview(tmp_path, turns):
    """ImageMagick 6 (the image) follows the first EXIF block, ImageMagick 7 and the JPEG decoder the last."""
    import io
    from PIL import Image
    from photo_fixtures import codec

    def block(turn):
        exif = Image.Exif()
        exif[274] = turn
        return b"\xff\xe1" + (len(exif.tobytes()) + 2).to_bytes(2, "big") + exif.tobytes()

    plain = io.BytesIO()
    Image.new("RGB", (1200, 800), "navy").save(plain, "JPEG")
    original = tmp_path / "original"
    original.write_bytes(plain.getvalue()[:2] + b"".join(map(block, turns)) + plain.getvalue()[2:])
    upright = subprocess.run(["/usr/bin/convert", "jpeg:" + str(original), "-auto-orient", "-format", "%w %h", "info:"],
                             check=True, capture_output=True, text=True).stdout
    result = codec(tmp_path, "preview", "image/jpeg")
    assert result.returncode == 0, result.stdout
    with Image.open(tmp_path / "preview.webp") as delivered:
        assert "%d %d" % delivered.size == upright


def test_unprofiled_cmyk_jpeg_stays_on_the_existing_renderer(tmp_path):
    from PIL import Image
    from photo_fixtures import codec
    Image.new("CMYK", (96, 64), (0, 120, 180, 0)).save(tmp_path / "original", "JPEG")
    result = codec(tmp_path, "preview", "image/jpeg")
    assert result.returncode == 0, result.stdout
    assert (tmp_path / "preview.jpg").is_file() and (tmp_path / "preview.webp").is_file()


@pytest.mark.parametrize("mime", ["image/jpeg", "image/heic"])
@pytest.mark.parametrize("written", ["2019:08:04 10:11:00", "2019-08-04T10:11"])
def test_the_one_pass_preview_keeps_the_capture_time(tmp_path, mime, written):
    import json
    from PIL import Image
    from photo_fixtures import codec

    original = tmp_path / "original"
    if mime == "image/jpeg":
        exif = Image.Exif()
        exif[34665] = {36867: written}
        Image.new("RGB", (96, 64), "red").save(original, "JPEG", exif=exif)
    else:
        stored = b"2019:08:04 10:11:00"
        assert PHONE.read_bytes().count(stored) == 1
        original.write_bytes(PHONE.read_bytes().replace(stored, written.encode().ljust(len(stored), b"\0")))
    result = codec(tmp_path, "preview", mime)
    assert result.returncode == 0, result.stdout
    # No raster in between: this is the one-pass way.
    assert not list(tmp_path.glob("*.jpg")) and not list(tmp_path.glob("*.png"))
    data = json.loads(next(s[7:] for s in result.stdout.splitlines() if s.startswith("result:")))
    assert data["captured_local"] == "2019:08:04 10:11:00"
