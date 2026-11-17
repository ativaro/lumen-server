"""The private native process boundary fails closed before invoking a codec."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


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
