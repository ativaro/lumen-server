"""Generate the source/build inventory from locks. Container OS packages are a separate artifact."""

import hashlib
from importlib.metadata import distribution
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]


def main():
    raw = subprocess.check_output(
        ["npm", "sbom", "--package-lock-only", "--omit=dev", "--sbom-format=cyclonedx"], cwd=ROOT / "web"
    )
    bom = json.loads(raw)
    packages = bom["components"]
    dependencies = bom.setdefault("dependencies", [])
    requirements = (ROOT / "requirements.lock").read_text().splitlines()
    hashed = (ROOT / "requirements-hashed.txt").read_text()
    assert {line.split()[0] for line in hashed.splitlines() if "==" in line} == set(requirements), (
        "Hash lock is out of date"
    )
    backend = []
    for row in requirements:
        name, version = row.split("==")
        dist = distribution(name)
        assert dist.version == version, "Installed runtime differs from lock: " + name
        ref = "pkg:pypi/" + quote(name) + "@" + quote(version)
        backend.append(ref)
        package = {"type": "library", "bom-ref": ref, "name": name, "version": version, "purl": ref}
        license = dist.metadata.get("License-Expression") or next(
            (
                x.split(" :: ")[-1]
                for x in dist.metadata.get_all("Classifier", [])
                if x.startswith("License ::")
            ),
            "See supplied notices",
        )
        package["licenses"] = [{"license": {"name": license}}]
        packages.append(package)
    for filename in ("compose.yaml", "deploy/container/compose.yaml", "deploy/Dockerfile", "deploy/Dockerfile.web", "deploy/Dockerfile.code-runtime", "deploy/Dockerfile.updater"):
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
    engine = (ROOT / "deploy/engine/build-engine.py").read_text()
    version = json.loads((ROOT / "deploy/engine-sdk/package.json").read_text())["dependencies"]["@opencode-ai/plugin"]
    commit = re.search(r'^COMMIT = "([a-f0-9]{40})"', engine, re.M)[1]
    ref = "pkg:generic/opencode@" + version
    packages.append(
        {
            "type": "application",
            "bom-ref": ref,
            "name": "opencode",
            "version": version,
            "purl": ref,
            "licenses": [{"license": {"id": "MIT"}}],
            "externalReferences": [
                {
                    "type": "distribution",
                    "url": "https://github.com/anomalyco/opencode/tree/" + commit,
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
        ("whisper.cpp", VERSION, SOURCE_URL, SOURCE_HASH, "CPU recognizer built from pinned source"),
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
    for path in (ROOT / "deploy/updater-tools").glob("*/build-info.txt"):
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
        name="lumen-server-web", licenses=[{"expression": "LicenseRef-Lumen-EULA"}]
    )
    packages.append(bom["metadata"]["component"])
    root_ref = "lumen-server-source"
    bom["metadata"]["component"] = {
        "type": "application",
        "bom-ref": root_ref,
        "name": "Lumen Server",
        "version": "0.1.0",
        "licenses": [{"expression": "LicenseRef-Lumen-EULA"}],
    }
    bom["metadata"]["properties"] = [
        {
            "name": "lumen:scope",
            "value": "Source dependencies, browser bundle inputs, OpenCode and pinned base images. Not a complete container OS SBOM.",
        },
        {"name": "lumen:requirements-sha256", "value": hashlib.sha256(hashed.encode()).hexdigest()},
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
