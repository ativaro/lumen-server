"""Build Linux-x64 OpenCode1.18.34 with SDK1.32 and the context-rebased stock patch.

Inputs beside this file: opencode-sdk132-stockpatch.diff, models.dev-api.json.gz.
Requires Python3.12+, git and network for public pinned source/dependency artifacts.
All writable HOME/cache/tmp/build files stay under --work. Never installs the engine.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import urllib.request
import zipfile

COMMIT = "aec0b9a6d8898f68f923aaf08b7306d931fd9d76"
SOURCE_SHA = "277b0f716a7b346b271b84ed0d7809b89110333634de847e49adcab1a1137285"
BUN_SHA = "951ee2aee855f08595aeec6225226a298d3fea83a3dcd6465c09cbccdf7e848f"
PATCH_SHA = "5ee8b5ff8574234d94d036bbfcc8a12aa19262e631f271ead106907b450c84bb"
PERMISSION_PATCH_SHA = "fda299bc9cae3124c21feb7b13da8a30c96371038e41ee99d01b9a642a57f720"
MODELS_GZ_SHA = "ef09f4449cb558a5ae8175bb42f597dad2975d3ab80f4b06de7621aee5848e68"
MODELS_SHA = "fd70d4edf75e6b29b624a2683b316bac61a871d5b0ca6122e4fbe4e99f7f41de"
SDK_PATCH_SHA = "0c1002ec36eb39da086fa4b795507604a6930f247eaa4ab73185b136a27c93e6"
SECURITY = {
    "dist/esm/shared/transport.js": "f7dcd589ddb082ace39102be318b781992eca999bf0ecf3468bed1d8a4cc67bc",
    "dist/cjs/shared/transport.js": "03d3b617af6d4092146864179ae21ac01713ab8b3c19013dcbebf2afb344dcd2",
    "dist/esm/client/sse.js": "64b547d94b2cf2d6f08bdc0c938ff7928f307d25fafacba78ef01d32c8e7cd77",
    "dist/cjs/client/sse.js": "87ec46188a6e4649233aba972536b50a38486bf4f850a8d16605684b1ff8222f",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verified(path, expected):
    if digest(path) != expected:
        raise RuntimeError("Artifact checksum mismatch: " + path.name)
    return path


def download(url, path, expected):
    with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as output:
        size = 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > 200 * 1024 * 1024:
                raise RuntimeError("Pinned download exceeded size bound")
            output.write(chunk)
    return verified(path, expected)


def build(work, output):
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Only Linux x64 is qualified by this recipe")
    assets = Path(__file__).resolve().parent
    patch = verified(assets / "opencode-sdk132-stockpatch.diff", PATCH_SHA)
    permission_patch = verified(assets / "opencode-permission-metadata.diff", PERMISSION_PATCH_SHA)
    models_gz = verified(assets / "models.dev-api.json.gz", MODELS_GZ_SHA)
    if shutil.disk_usage(work.parent).free < 4 * 1024**3:
        raise RuntimeError("At least4GiB free required on the chosen build volume")
    os.umask(0o077)
    work.mkdir(mode=0o700)
    for name in ("downloads", "home", "cache", "tmp", "tools"):
        (work / name).mkdir(mode=0o700)
    urls = {
        "source": f"https://codeload.github.com/anomalyco/opencode/tar.gz/{COMMIT}",
        "bun": "https://github.com/oven-sh/bun/releases/download/bun-v1.3.14/bun-linux-x64.zip",
    }
    archive = download(urls["source"], work / "downloads/source.tar.gz", SOURCE_SHA)
    bun_zip = download(urls["bun"], work / "downloads/bun.zip", BUN_SHA)
    with tarfile.open(archive) as source:
        members = source.getmembers()
        if len(members) > 40000 or sum(m.size for m in members) > 1024**3:
            raise RuntimeError("Pinned source archive exceeded bounds")
        source.extractall(work, filter="data")
    source = work / ("opencode-" + COMMIT)
    before = {str(p.relative_to(source)): digest(p) for p in source.rglob("*") if p.is_file() and not p.is_symlink()}
    with zipfile.ZipFile(bun_zip) as archive:
        binary = work / "tools/bun"
        binary.write_bytes(archive.read("bun-linux-x64/bun"))
        binary.chmod(0o700)
    models = work / "downloads/models.json"
    models.write_bytes(gzip.decompress(models_gz.read_bytes()))
    verified(models, MODELS_SHA)
    env = {"PATH": str(work / "tools") + ":/usr/bin:/bin", "HOME": str(work / "home"),
           "TMPDIR": str(work / "tmp"), "XDG_CONFIG_HOME": str(work / "home/config"),
           "XDG_DATA_HOME": str(work / "home/data"), "XDG_STATE_HOME": str(work / "home/state"),
           "XDG_CACHE_HOME": str(work / "cache"), "BUN_INSTALL_CACHE_DIR": str(work / "cache/bun"),
           "LANG": "C.UTF-8", "CI": "true", "OPENCODE_VERSION": "1.18.34", "OPENCODE_CHANNEL": "latest",
           "OPENCODE_DISABLE_AUTOUPDATE": "true", "MODELS_DEV_API_JSON": str(models)}

    def run(command, log, cwd=source):
        with (work / log).open("wb") as handle:
            subprocess.run(command, cwd=cwd, env=env, stdout=handle, stderr=subprocess.STDOUT, check=True, timeout=900)

    if subprocess.check_output([str(binary), "--version"], env=env, text=True).strip() != "1.3.14":
        raise RuntimeError("Unexpected Bun version")
    run(["git", "apply", "--check", str(patch)], "patch-check.log")
    run(["git", "apply", str(patch)], "patch-apply.log")
    run(["git", "apply", "--check", str(permission_patch)], "permission-patch-check.log")
    run(["git", "apply", str(permission_patch)], "permission-patch-apply.log")
    run([str(binary), "install", "--filter", "./packages/opencode", "--ignore-scripts", "--frozen-lockfile"], "install.log")
    sdk = source / "packages/opencode/node_modules/@modelcontextprotocol/sdk"
    if json.loads((sdk / "package.json").read_text())["version"] != "1.32.0":
        raise RuntimeError("Unexpected MCP SDK version")
    for name, expected in SECURITY.items():
        verified(sdk / name, expected)
    verified(source / "patches/@modelcontextprotocol%2Fsdk@1.32.0.patch", SDK_PATCH_SHA)
    run([str(binary), "test", "test/permission/next.test.ts"], "permission-v1-tests.log", source / "packages/opencode")
    run([str(binary), "test", "test/permission.test.ts"], "permission-v2-tests.log", source / "packages/core")
    run([str(binary), "run", "packages/opencode/script/build.ts", "--single", "--skip-install", "--skip-embed-web-ui"], "build.log")
    changed = sorted(name for name, value in before.items() if digest(source / name) != value)
    if changed != ["bun.lock", "package.json", "packages/core/src/permission.ts", "packages/core/test/permission.test.ts",
                   "packages/opencode/package.json", "packages/opencode/src/permission/index.ts", "packages/opencode/test/permission/next.test.ts"]:
        raise RuntimeError("Unexpected original source-file changes")
    engine = source / "packages/opencode/dist/opencode-linux-x64/bin/opencode"
    version = subprocess.check_output([str(engine), "--version"], cwd=source, env=env, timeout=20, text=True).strip()
    if version != "1.18.34":
        raise RuntimeError("Unexpected engine version")
    output.mkdir(mode=0o700)
    shutil.copy2(engine, output / "opencode")
    (output / "opencode").chmod(0o755)
    for name, file in {"OpenCode-MIT.txt": source / "LICENSE", "MCP-SDK-MIT.txt": sdk / "LICENSE",
                       "source.tar.gz": work / "downloads/source.tar.gz", "upstream-source.patch": patch,
                       "models.dev-api.json.gz": models_gz, "permission-metadata.patch": permission_patch}.items():
        shutil.copy2(file, output / name)
    receipt = {"version": version, "target": "linux-x64", "binary_sha256": digest(output / "opencode"),
               "source_commit": COMMIT, "source_archive_sha256": SOURCE_SHA, "source_urls": urls,
               "bun_version": "1.3.14", "bun_archive_sha256": BUN_SHA, "sdk_version": "1.32.0",
               "source_patch_sha256": PATCH_SHA, "stock_sdk_patch_rebased_sha256": SDK_PATCH_SHA,
               "permission_patch_sha256": PERMISSION_PATCH_SHA,
               "models_snapshot_sha256": MODELS_SHA, "changed_original_files": changed,
               "added_source_file": "patches/@modelcontextprotocol%2Fsdk@1.32.0.patch",
               "sdk_security_files_verified": SECURITY, "stock_patch_functional_additions_removals_retained": True,
               "headless_web_ui_not_embedded": True, "all_platform_downloads_or_builds": False,
               "runtime_installation": False, "behavioral_probe_performed_by_recipe": False,
               "build_logs": {name: digest(work / name) for name in ("patch-check.log", "patch-apply.log", "permission-patch-check.log", "permission-patch-apply.log", "permission-v1-tests.log", "permission-v2-tests.log", "install.log", "build.log")},
               "recipe_sha256": digest(Path(__file__).resolve())}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps({"output": str(output), "binary_sha256": receipt["binary_sha256"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build(args.work.resolve(), args.output.resolve())
