"""Generate the source/build inventory from locks. Container OS packages are a separate artifact."""

import json
from pathlib import Path
import re
import subprocess
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def web_inventory():
    # npm --omit=dev drops even some optional dependencies of production
    # packages. Use the lock's flags, retaining both direct and nested versions.
    web = ROOT / "web"
    lock = json.loads((web / "package-lock.json").read_bytes())["packages"]
    required = {path.rsplit("node_modules/", 1)[-1] + "@" + row["version"]
                for path, row in lock.items() if path and not row.get("dev")}
    bom = json.loads(subprocess.check_output(
        ["npm", "sbom", "--package-lock-only", "--include=dev", "--sbom-format=cyclonedx"], cwd=web
    ))
    bom["components"] = [p for p in bom["components"] if p["bom-ref"] in required]
    if required != {p["bom-ref"] for p in bom["components"]}:
        raise ValueError("Missing web dependency from package-lock.json")
    included = required | {bom["metadata"]["component"]["bom-ref"]}
    bom["dependencies"] = [{"ref": d["ref"], "dependsOn": [r for r in d["dependsOn"] if r in required]}
                           for d in bom["dependencies"] if d["ref"] in included]
    return bom


def main():
    bom = web_inventory()
    packages = bom["components"]
    dependencies = bom["dependencies"]
    backend = []
    for filename in ("compose.yaml", "deploy/container/compose.yaml", "deploy/Dockerfile", "deploy/Dockerfile.web", "deploy/Dockerfile.code-runtime", "deploy/Dockerfile.updater", "deploy/rest-server/Dockerfile"):
        for image in re.findall(r"[\w./:-]+@sha256:[a-f0-9]{64}", (ROOT / filename).read_text()):
            ref = "container:" + image
            if any(p["bom-ref"] == ref for p in packages):
                continue
            name, digest = image.split("@sha256:")
            packages.append(
                {
                    "type": "container",
                    "bom-ref": ref,
                    "name": name,
                    "hashes": [{"alg": "SHA-256", "content": digest}],
                    "properties": [
                        {
                            "name": "lumen:scope",
                            "value": "base image; OS package inventory generated at release",
                        }
                    ],
                }
            )
            backend.append(ref)
    engine = json.loads((ROOT / "deploy/engine/upstream.json").read_bytes())
    version, commit = engine["version"], engine["commit"]
    ref = "pkg:generic/opencode@" + version
    packages.append(
        {
            "type": "application",
            "bom-ref": ref,
            "name": "opencode",
            "version": version,
            "purl": ref,
            "hashes": [{"alg": "SHA-256", "content": engine["release"]["binary_sha256"]}],
            "licenses": [{"license": {"id": "MIT"}}],
            "externalReferences": [
                {
                    "type": "distribution",
                    "url": f"https://github.com/anomalyco/opencode/releases/download/v{version}/opencode-linux-x64-baseline.tar.gz",
                    "hashes": [{"alg": "SHA-256", "content": engine["release"]["archive_sha256"]}],
                },
                {
                    "type": "vcs",
                    "url": "https://github.com/anomalyco/opencode/tree/" + commit,
                }
            ],
            "properties": [
                {
                    "name": "lumen:scope",
                    "value": "Not in the published images: the running server downloads it from its makers. An image built from source carries it.",
                }
            ],
        }
    )
    backend.append(ref)
    media = json.loads((ROOT / "server/media_models.json").read_text())
    speech = media["speech"]
    VERSION, SOURCE_URL, SOURCE_HASH = speech["version"], speech["source_url"], speech["source_hash"]
    MODEL_URL, MODEL_HASH = speech["model_url"], speech["model_hash"]

    for name, version, url, digest, scope in (
        ("whisper.cpp", VERSION, SOURCE_URL, SOURCE_HASH, "CPU recognizer built from pinned source, changed by deploy/fetch_speech.py"),
        (
            "whisper-small-q5_1",
            "5359861c739e955e79d9a303bcbc70fb988958b1",
            MODEL_URL,
            MODEL_HASH,
            "Optional administrator-installed public model; not included in the image",
        ),
    ):
        ref = "pkg:generic/" + name + "@" + version
        packages.append(
            {
                "type": "application",
                "bom-ref": ref,
                "name": name,
                "version": version,
                "purl": ref,
                "hashes": [{"alg": "SHA-256", "content": digest}],
                "licenses": [{"license": {"id": "MIT"}}],
                "externalReferences": [{"type": "distribution", "url": url}],
                "properties": [{"name": "lumen:scope", "value": scope}],
            }
        )
        backend.append(ref)
    voice = media["voice"]
    VOICE_VERSION, VOICE_SOURCE, VOICE_HASH = voice["version"], voice["source_url"], voice["source_hash"]
    MODELS, BASE_URL, REVISION = [tuple(m) for m in voice["models"]], voice["base_url"], voice["revision"]

    for name, version, url, checksum, license_id in [
        ("llama.cpp", VOICE_VERSION, VOICE_SOURCE, VOICE_HASH, "MIT"),
        *[(name, REVISION, BASE_URL + name, checksum, "Apache-2.0") for name, _, checksum in MODELS],
    ]:
        ref = "pkg:generic/" + name + "@" + version
        packages.append(
            {
                "type": "application",
                "bom-ref": ref,
                "name": name,
                "version": version,
                "purl": ref,
                "hashes": [{"alg": "SHA-256", "content": checksum}],
                "licenses": [{"license": {"id": license_id}}],
                "externalReferences": [{"type": "distribution", "url": url}],
            }
        )
        backend.append(ref)
    # Photo command: only required modules, not historical go.mod-only sums.
    licenses = {
        "github.com/disintegration/imaging": "MIT",
        "github.com/rwcarlsen/goexif": "BSD-2-Clause",
        "golang.org/x/image": "BSD-3-Clause",
    }
    sums = dict(
        (name + "@" + version, checksum)
        for name, version, checksum in (
            line.split() for line in (ROOT / "media-tools/go.sum").read_text().splitlines()
        )
    )
    modules = re.findall(
        r"(github\.com/[^\s]+|golang\.org/[^\s]+)\s+(v[^\s]+)", (ROOT / "media-tools/go.mod").read_text()
    )
    go_version = re.search(r"FROM golang:([0-9.]+)-", (ROOT / "deploy/Dockerfile").read_text())[1]
    for name, version in [("stdlib", go_version), *modules]:
        ref = "pkg:golang/" + name + "@" + version
        component = {
            "type": "library",
            "bom-ref": ref,
            "name": name,
            "version": version,
            "purl": ref,
            "licenses": [{"license": {"id": "BSD-3-Clause" if name == "stdlib" else licenses[name]}}],
            "properties": [{"name": "lumen:scope", "value": "offline lumen-media photo processor"}],
        }
        if name != "stdlib":
            component["properties"].append(
                {"name": "lumen:go-module-integrity", "value": sums[name + "@" + version]}
            )
        packages.append(component)
        backend.append(ref)
    web_ref = bom["metadata"]["component"]["bom-ref"]
    seen = {p["bom-ref"] for p in packages}
    for path in sorted((ROOT / "deploy/updater-tools").glob("*/build-info.txt")):
        lines = path.read_text().splitlines()
        modules = [("stdlib", re.search(r"\bgo([0-9.]+)", lines[0])[1], None)]
        modules.extend((parts[1], parts[2], parts[3] if len(parts) > 3 else None)
                       for line in lines if len(parts := line.split()) >= 3 and parts[0] == "dep")
        for name, version, checksum in modules:
            ref = f"pkg:golang/{name}@{version}"
            if ref in seen:
                continue
            seen.add(ref)
            properties = [{"name": "lumen:scope", "value": "isolated updater tool: " + path.parent.name}]
            if checksum:
                properties.append({"name": "lumen:go-module-integrity", "value": checksum})
            packages.append({"type": "library", "bom-ref": ref, "name": name, "version": version,
                "purl": ref, "licenses": [{"license": {"name": "See supplied updater-tools module notices"}}], "properties": properties})
            backend.append(ref)
    rust_notices = {(r["name"], r["version"]): r for r in json.loads((ROOT / "licenses/updater/index.json").read_text())}
    for package in tomllib.loads((ROOT / "updater/Cargo.lock").read_text())["package"]:
        if "source" not in package or (package["name"], package["version"]) not in rust_notices:
            continue
        name, version = package["name"], package["version"]
        ref = f"pkg:cargo/{name}@{version}"
        packages.append({"type": "library", "bom-ref": ref, "name": name, "version": version,
            "purl": ref, "hashes": [{"alg": "SHA-256", "content": package["checksum"]}],
            "licenses": [{"expression": rust_notices[(name, version)]["license"]}],
            "properties": [{"name": "lumen:scope", "value": "isolated Rust server updater"}]})
        backend.append(ref)
    bom["metadata"]["component"].update(
        name="lumen-server-web", licenses=[{"expression": "AGPL-3.0-only"}]
    )
    packages.append(bom["metadata"]["component"])
    root_ref = "lumen-server-source"
    bom["metadata"]["component"] = {
        "type": "application",
        "bom-ref": root_ref,
        "name": "Lumen Server",
        "version": "0.1.0",
        "licenses": [{"expression": "AGPL-3.0-only"}],
    }
    bom["metadata"]["properties"] = [
        {
            "name": "lumen:scope",
            "value": "Source dependencies, browser bundle inputs, OpenCode and pinned base images. Not a complete container OS SBOM.",
        },
    ]
    dependencies.append({"ref": root_ref, "dependsOn": [web_ref, *backend]})
    refs = [p["bom-ref"] for p in packages]
    assert len(refs) == len(set(refs)), "Duplicate component identity"
    from cyclonedx.validation.json import JsonStrictValidator
    from cyclonedx.schema import SchemaVersion

    error = JsonStrictValidator(SchemaVersion.V1_5).validate_str(json.dumps(bom))
    if error:
        raise ValueError(str(error))
    target = ROOT / "sbom/source.cdx.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(bom, ensure_ascii=False, indent=2) + "\n")
    print(f"Generated CycloneDX source inventory: {len(packages)} components.")


if __name__ == "__main__":
    main()
