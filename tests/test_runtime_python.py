"""The shipped images carry no Python program of the server, and the native programs start none."""
import ast
import os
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


def test_the_two_engine_variants_are_never_taken_for_each_other():
    # With an empty stage, BuildKit took `COPY --from=engine / /` for the same step in both variants: a build after a
    # public one had no OpenCode (measured 26.12.2026 with a stand-in recipe).
    for recipe in ("Dockerfile", "Dockerfile.code-runtime"):
        text = (ROOT / "deploy" / recipe).read_text()
        fetched = text[text.index("FROM scratch AS engine-fetched"):text.index("FROM engine-${LUMEN_ENGINE} AS engine")]
        assert "\nCOPY " in fetched, recipe


def test_the_image_has_a_second_build_of_each_speech_program_for_older_processors():
    # media_catalog.rs starts `<program>-sse42` where AVX2, FMA, F16C or BMI2 is missing: the image has to carry it,
    # built without them.
    recipe = re.sub(r"\\\n", " ", (ROOT / "deploy/Dockerfile").read_text())
    older = re.search(r'^ENV OLDER="(.*)"$', recipe, re.M)
    assert older, "deploy/Dockerfile names no switches for the second build"
    older = older[1].split()
    assert {f"-DGGML_{name}=OFF" for name in ("AVX", "AVX2", "FMA", "F16C", "BMI2")} <= set(older)
    final = recipe[recipe.rindex("\nFROM "):]
    for name in ("whisper-cli", "llama-tts"):
        copied = re.search(rf"^COPY --from=\S+ (/build/\S+/older)/bin/{name} /usr/local/bin/{name}-sse42$", final, re.M)
        assert copied, name
        # The folder that is shipped is the one configured with the switches, not a second ordinary build.
        assert re.search(rf"\bbuild {copied[1]} \$OLDER\b", recipe), name


def test_the_image_ships_no_python_program():
    names = shipped()
    # The photo models were the last Python helpers; `lumen-photo-ai` (rust/photo-ai) runs them now.
    assert not names
    recipe = (ROOT / "deploy/Dockerfile").read_text()
    final = recipe[recipe.rindex("\nFROM "):]
    assert "/opt/photo-ai" not in recipe and "photo_edit_vendor" not in final and ".pth" not in final
    # Native programs start behind `lumen-backend isolate`; their Python launchers are gone.
    assert not {"speech_exec", "voice_exec", "photo_ocr_exec", "code_engine"} & names
    # Photo rasters and video previews are native (photo_raster.rs, photo_codec.rs).
    gone = {"photo_decode", "photo_formats", "photo_exec", "photo_video_exec", "photo_inference", "photo_categories",
            "photo_models", "photo_edit_inference", "photo_edit_models"}
    assert not (SERVER / "photo_edit_vendor").exists()
    assert not gone & names and not [name for name in gone if (SERVER / (name + ".py")).exists()]
    # The PDF workshop is the native document core: its Python engine and Qt runtime left with it.
    assert not {name for name in names if name.startswith("compose_")}
    assert not [*SERVER.glob("compose_*"), *(ROOT / "deploy").glob("compose_*")]
    # The backend images have no interpreter at all: their final stages start from Debian, no pip runs there, and
    # the system Python's lock files are gone. Python exists only in build stages (model export, engine build).
    for recipe in ("Dockerfile", "Dockerfile.rust"):
        text = (ROOT / "deploy" / recipe).read_text()
        last = text[text.rindex("\nFROM "):]
        assert last.startswith("\nFROM debian:bookworm-slim@sha256:") and "pip install" not in last, recipe
    assert not (ROOT / "requirements.lock").exists() and not (ROOT / "requirements-hashed.txt").exists()
    # The native programs start and embed no Python: no program of the server tree, no interpreter, no
    # script for the build machines (`lumen-code-agent` runs there instead).
    sources = [path for path in (ROOT / "rust").rglob("*.rs") if "target" not in path.parts]
    # Comments may name retired programs or the sandbox the isolation tests compare with.
    source = re.sub(r"//.*", "", "\n".join(path.read_text() for path in sources))
    started = set(re.findall(r'"server\.(\w+)"', source)) | set(re.findall(r"server/(\w+)\.py", source))
    started |= set(re.findall(r"from server\.(\w+) import", source))
    assert not started
    assert not re.findall(r"include_(?:str|bytes)!\([^)]*\.py\"", source)
    assert not re.findall(r'Command::new\("python|"python3?",\s*"-|python3? -[cIu]\b', source)
    assert "LUMEN_PHOTO_AI_PYTHON" not in source
    for name in ("code_ssh_agent", "code_transfer", "code_git_actions", "code_pull_requests"):
        assert not (SERVER / (name + ".py")).exists()
    # What remains under server/ is the sandbox the isolation tests compare with.
    remaining = {path.stem for path in SERVER.glob("*.py")} - {"__init__"}
    assert remaining == {"sandbox"}
    for name in sorted(remaining):
        _, external = imports(SERVER / (name + ".py"))
        assert not external & FORBIDDEN, (name, external & FORBIDDEN)
    # No image build copies a Python program of the server tree.
    for recipe in ("Dockerfile", "Dockerfile.rust", "Dockerfile.code-runtime"):
        assert not re.search(r"server/\w+\.py", (ROOT / "deploy" / recipe).read_text()), recipe
    final = (ROOT / "deploy/Dockerfile").read_text()
    assert "uvicorn" not in final and "COPY --chown=lumen:lumen server ./server" not in final
    assert not re.search(r"compose_|pyside|\bqt", final, re.I)
    assert 'CMD ["/usr/local/bin/lumen-backend","api"]' in final


def test_every_image_recipe_copies_the_files_its_compiler_reads():
    """include_str!, include_bytes! and #[path] can name a file outside the crate. The recipe that compiles the crate has
    to copy it: without it the image does not build."""
    missing = []
    for recipe in ("Dockerfile", "Dockerfile.rust", "Dockerfile.code-runtime", "Dockerfile.updater"):
        text = re.sub(r"\\\n", " ", (ROOT / "deploy" / recipe).read_text())
        for stage in re.split(r"^(?=FROM )", text, flags=re.M):
            if not re.search(r"cargo (build|test)", stage):
                continue
            copied = [source.removeprefix("./").rstrip("/") for line in stage.splitlines()
                      if line.startswith("COPY ") and "--from=" not in line
                      for source in line.split()[1:-1] if not source.startswith("--")]
            for crate in re.findall(r"--manifest-path (\S+)/Cargo\.toml", stage) or ["updater"]:
                for source in (ROOT / crate / "src").rglob("*.rs"):
                    code = source.read_text()
                    if "cargo test" not in stage:  # what only tests read is not needed for the program
                        if source.stem.endswith("tests"):
                            continue
                        code = code.split("#[cfg(test)]\nmod ")[0]
                    for found in re.findall(r'(?:include_(?:str|bytes)!\(\s*|#\[path = )"([^"]+)"', code):
                        target = Path(os.path.normpath(source.parent / found)).relative_to(ROOT).as_posix()
                        if not any(target == item or target.startswith(item + "/") for item in copied):
                            missing.append(f"{recipe}: {source.relative_to(ROOT)} reads {target}")
    assert not missing, "\n".join(sorted(set(missing)))


def ignored(path):
    """.dockerignore as Docker reads it: the last rule that matches the file or one of its folders wins."""
    parts, out = path.split("/"), False
    names = ["/".join(parts[:end]) for end in range(1, len(parts) + 1)]
    for rule in (ROOT / ".dockerignore").read_text().split():
        pattern = "".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(bit, re.escape(bit))
                          for bit in re.split(r"(\*\*|\*|\?)", rule.lstrip("!").rstrip("/")))
        if any(re.fullmatch(pattern, name) for name in names):
            out = not rule.startswith("!")
    return out


def test_the_web_recipe_gets_every_file_the_page_reads_from_outside_web():
    """The page imports files from beside web/ (`?url`, `?raw`, JSON). The recipe has to copy each one and
    .dockerignore has to let it through, and names nothing that is gone: else the image does not build, and no test in
    the source tree sees it."""
    text = re.sub(r"\\\n", " ", (ROOT / "deploy/Dockerfile.web").read_text())
    stage = next(stage for stage in re.split(r"^(?=FROM )", text, flags=re.M) if "npm run build" in stage)
    copied = [source for line in stage.splitlines() if line.startswith("COPY ") for source in line.split()[1:-1]]
    assert not [source for source in copied if not any(ROOT.glob(source))], "copied by deploy/Dockerfile.web, not in the tree"
    read = {Path(os.path.normpath(source.parent / found)).relative_to(ROOT).as_posix()
            for source in (ROOT / "web/src").rglob("*.*")
            for found in re.findall(r"""(?:\bfrom\s|\bimport\b|new URL\()\s*\(?\s*["'](\.\.?/[^"'?]+)""",
                                    source.read_text(errors="ignore"))}
    outside = {path for path in read if not path.startswith("web/")}
    assert "server/lumen_about.json" in outside
    assert not sorted(path for path in outside if path not in copied), "not copied by deploy/Dockerfile.web"
    assert not sorted(filter(ignored, outside)), "kept out by .dockerignore"
