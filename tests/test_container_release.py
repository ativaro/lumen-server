import importlib.util
import json
from pathlib import Path
import tarfile
import pytest

spec = importlib.util.spec_from_file_location(
    "container_release", Path(__file__).resolve().parents[1] / "deploy/container_release.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_package_contains_only_fixed_images_launcher_and_public_metadata(tmp_path):
    images = {
        name: "registry.test/lumen/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")
    }
    updater = "registry.test/lumen/updater@sha256:" + "a" * 64
    result = m.pack(tmp_path / "out", images, "b" * 40, updater)
    with tarfile.open(result["archive"]) as archive:
        required = {
            "lumen-server/" + n
            for n in (
                "compose.yaml",
                "lumen",
                "README.md",
                "LICENSE",
                "THIRD_PARTY_NOTICES.md",
                "release.json",
                "images.env",
                "updates",
                "updater.image",
                "docs/server-updates.md",
            )
        }
        assert required <= set(archive.getnames())
        assert all(name in required or name.startswith(("lumen-server/licenses/updater/", "lumen-server/licenses/updater-tools/")) for name in archive.getnames())
        assert "lumen-server/licenses/updater/index.json" in archive.getnames()
        manifest = json.load(archive.extractfile("lumen-server/release.json"))
        assert manifest["images"] == images
        assert archive.getmember("lumen-server/lumen").mode == 0o755
    with pytest.raises(FileExistsError):
        m.pack(tmp_path / "out", images, "b" * 40, updater)


@pytest.mark.parametrize(
    "value",
    [
        "image:latest",
        "image@sha256:bad",
        "image@sha256:" + "a" * 64 + "\nBAD=x",
        "bad$(id)@sha256:" + "a" * 64,
    ],
)
def test_mutable_or_injected_images_are_rejected_without_output(tmp_path, value):
    images = {name: "registry.test/" + name + "@sha256:" + "a" * 64 for name in ("api", "web", "db", "rest", "code_runtime")}
    images["api"] = value
    with pytest.raises(ValueError):
        m.pack(tmp_path / "out", images, "b" * 40, "registry.test/updater@sha256:" + "a" * 64)
    assert not (tmp_path / "out").exists()
