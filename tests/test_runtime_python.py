"""The shipped backend image carries only the sandboxed helper programs the native owner starts."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
SERVER = ROOT / "server"
FORBIDDEN = {"fastapi", "starlette", "uvicorn", "psycopg", "psycopg_pool", "pydantic", "httpx"}


def shipped():
    """Module names the package image copies from server/ (deploy/Dockerfile, final stage)."""
    recipe = re.sub(r"\\\n", " ", (ROOT / "deploy/Dockerfile").read_text())
    final = recipe[recipe.rindex("\nFROM "):]
    names = set()
    for line in final.splitlines():
        if line.startswith("COPY ") and "--from=" not in line:
            names.update(Path(part).stem for part in line.split()[1:-1] if re.fullmatch(r"server/\w+\.py", part))
    return names


def imports(path):
    local, external = set(), set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                local.update([node.module.split(".")[0]] if node.module else [alias.name for alias in node.names])
            elif node.module and node.module.split(".")[0] == "server":
                local.update(node.module.split(".")[1:2] or [alias.name for alias in node.names])
            elif node.module:
                external.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                (local if parts[0] == "server" else external).add(parts[1] if parts[0] == "server" and len(parts) > 1 else parts[0])
    return local, external


def test_the_image_ships_exactly_the_helper_programs_and_their_imports():
    names = shipped()
    assert {"sandbox", "photo_edit_inference"} <= names
    # Native programs start behind `lumen-backend isolate`; their Python launchers are gone.
    assert not {"speech_exec", "voice_exec", "photo_ocr_exec", "code_engine"} & names
    # Photo rasters and video previews are native (photo_raster.rs, photo_codec.rs).
    # So is the photo analysis (rust/photo-ai, `lumen-photo-ai`); only the editing models still run in Python.
    gone = {"photo_decode", "photo_formats", "photo_exec", "photo_video_exec",
            "photo_inference", "photo_categories", "photo_models"}
    assert not gone & names and not [name for name in gone if (SERVER / (name + ".py")).exists()]
    # The PDF workshop is the native document core: its Python engine and Qt runtime left with it.
    assert not {name for name in names if name.startswith("compose_")}
    assert not [*SERVER.glob("compose_*"), *(ROOT / "deploy").glob("compose_*")]
    # No Python package is installed into the image's own interpreter; the photo AI brings its environment.
    assert not (ROOT / "requirements.lock").read_text().split()
    assert "==" not in (ROOT / "requirements-hashed.txt").read_text()
    # Every Python program the native owner starts is shipped.
    source = "\n".join(path.read_text() for path in (ROOT / "rust/src").rglob("*.rs"))
    started = set(re.findall(r'"server\.(\w+)"', source)) | set(re.findall(r"server/(\w+)\.py", source))
    started |= set(re.findall(r"from server\.(\w+) import", source))
    # The project runtime image ships the scripts it sends to build hosts; the backend image does not.
    started -= {"code_git_actions", "code_pull_requests", "code_ssh_agent", "code_transfer"}
    assert started and started <= names, started - names
    folders = {path.name for path in SERVER.iterdir() if path.is_dir()}
    for name in sorted(names - {"__init__"}):
        local, external = imports(SERVER / (name + ".py"))
        # A helper imports only shipped modules (or shipped folders) and never the retired server stack.
        siblings = {item for item in local | external if (SERVER / (item + ".py")).is_file()}
        assert siblings <= names, (name, siblings - names)
        assert local - siblings <= folders, (name, local - siblings - folders)
        assert not external & FORBIDDEN, (name, external & FORBIDDEN)
    final = (ROOT / "deploy/Dockerfile").read_text()
    assert "uvicorn" not in final and "COPY --chown=lumen:lumen server ./server" not in final
    assert not re.search(r"compose_|pyside|\bqt", final, re.I)
    assert 'CMD ["/usr/local/bin/lumen-backend","api"]' in final
