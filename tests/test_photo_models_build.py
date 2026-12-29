"""The photo editing models are fetched, rewritten and checked by files that must name the same things: the pins in
lumen-photo-ai, the fetch and convert scripts, the Dockerfile and the pinned state. Static, no model runs."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))


def read(path):
    return (ROOT / path).read_text()


def test_the_cutout_source_is_pinned_the_same_in_the_program_and_the_fetch_script():
    from fetch_photo_edit_models import MODEL_FILES, SOURCES
    import convert_photo_edit

    edit = read("rust/photo-ai/src/edit.rs")
    name, digest = re.search(r'const CUTOUT: \(&str, &str\) = \(\s*"([^"]+)",\s*"([0-9a-f]{64})"', edit).groups()
    assert (name, digest) == (convert_photo_edit.CUTOUT_SOURCE, MODEL_FILES[name])
    assert re.search(r'const CUTOUT_EXPORT: &str = "%s";' % re.escape(convert_photo_edit.CUTOUT), edit)
    assert SOURCES[name][0].startswith("https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/resolve/")
    assert f'"{name}":"{digest}"' in read("rust/src/taskexec_photo.rs")


def test_the_pinned_state_holds_the_exports_and_not_the_sources():
    pinned = {line.split("  ")[1] for line in read("deploy/photo-models.sha256").splitlines()}
    assert {"opt/photo-edit-models/birefnet-lite.onnx", "opt/photo-edit-models/realesr.onnx",
            "opt/photo-edit-models/edit.json"} <= pinned
    assert not [name for name in pinned if "source" in name or name.endswith(".pth")]
    dockerfile = read("deploy/Dockerfile")
    assert "rm /opt/photo-edit-models/*.pth /opt/photo-edit-models/birefnet-lite-source.onnx" in dockerfile


def test_the_image_build_checks_the_editing_models_inside_the_address_space_of_an_editing_job():
    """An editing job gets this much address space (photo_codec.rs). If a model or a library needs more, the image
    build must fail instead of every cutout."""
    gibibytes = int(re.search(r"\[(\d+) << 30, limits\[0\], limits\[1\]\]", read("rust/src/photo_codec.rs"))[1])
    dockerfile = read("deploy/Dockerfile")
    found = re.search(r"prlimit --as=(\d+) lumen-photo-ai check /opt/photo-edit-models", dockerfile)
    assert found, "the image build must run `lumen-photo-ai check` on the editing models under `prlimit --as`"
    assert int(found[1]) == gibibytes << 30


def test_the_category_models_and_prepared_prompts_match_the_release_state():
    import hashlib
    import json
    from fetch_photo_models import MODEL_FILES, SOURCES

    siglip = read("rust/photo-ai/src/siglip.rs")
    pins = dict(line.split("  ")[::-1] for line in read("deploy/photo-models.sha256").splitlines())
    for name in ("siglip2-vision.onnx", "text_model.onnx", "tokenizer.json"):
        assert MODEL_FILES[name] in siglip
        assert "/resolve/dedd1e35000301332db9d8d769b3c0f9d5af72ad/" in SOURCES[name][0]
    assert pins["opt/photo-models/siglip2-vision.onnx"] == MODEL_FILES["siglip2-vision.onnx"]
    assert "opt/photo-models/text_model.onnx" not in pins and "opt/photo-models/tokenizer.json" not in pins
    frozen = (ROOT / "deploy/photo-models/siglip2.json").read_bytes()
    digest = hashlib.sha256(frozen).hexdigest()
    assert pins["opt/photo-models/siglip2.json"] == digest and digest in siglip
    assert json.loads(frozen)["categories"] == json.loads(read("rust/photo-ai/src/categories.json"))


def test_the_face_code_is_compiled_for_no_more_than_the_installer_asks_for():
    """The image's photo program runs on every x86-64 processor from SSE4.2 on; `-mavx` made the whole of it stop on
    one without AVX. The face numbers are the same bit for bit with and without."""
    assert re.findall(r'build\.flag\("([^"]+)"\)', read("rust/photo-ai/build.rs")) == ["-msse4.2"]
    assert "-msse4.2 on x86_64" in read("licenses/photos/dlib-provenance.json")
