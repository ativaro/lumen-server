"""Use the image's locked SDK in each private OpenCode profile, without installing."""
import json
from pathlib import Path
import shutil

ENGINE_SDK = Path("/usr/local/lib/lumen-engine-sdk")


def prepare_sdk(directory):
    try:
        package = json.loads((ENGINE_SDK / "package.json").read_text())
        lock = json.loads((ENGINE_SDK / "package-lock.json").read_text())
        installed = json.loads((ENGINE_SDK / "node_modules/@opencode-ai/plugin/package.json").read_text())
        if not (
            package["dependencies"]["@opencode-ai/plugin"] == "1.18.34"
            and lock["packages"][""]["dependencies"]["@opencode-ai/plugin"] == "1.18.34"
            and lock["packages"]["node_modules/@opencode-ai/plugin"]["version"] == "1.18.34"
            and installed["version"] == "1.18.34"
            and (ENGINE_SDK / "node_modules/@opencode-ai/plugin/dist/index.js").is_file()
        ):
            raise ValueError("Invalid packaged engine SDK")
    except (OSError, ValueError, KeyError, TypeError):
        raise RuntimeError("Die vorgepackten Engine-Abhängigkeiten fehlen oder sind ungültig. Bitte das Server-Image neu installieren.") from None
    if directory.is_symlink() or directory.parent.is_symlink():
        raise RuntimeError("Die Engine-Konfiguration enthält eine unzulässige Verknüpfung.")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("package.json", "package-lock.json"):
        if (directory / name).is_symlink():
            (directory / name).unlink()
        shutil.copyfile(ENGINE_SDK / name, directory / name)
    modules = directory / "node_modules"
    if modules.is_symlink():
        modules.unlink()
    elif modules.exists():
        shutil.rmtree(modules)
    modules.symlink_to(ENGINE_SDK / "node_modules", target_is_directory=True)
