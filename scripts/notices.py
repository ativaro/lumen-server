"""Collect the installed distributions' notices without replacing their licenses."""

import importlib.metadata as metadata
import hashlib
import subprocess
import json
import re
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
destination = root / "licenses"
destination.mkdir(exist_ok=True)
existing = {(name.split('/')[0].strip(), version.strip()): (name.strip(), license.strip())
            for name, version, license in re.findall(r'^\| ([^|]+) \| ([^|]+) \| ([^|]+) \|$',
                (root / "THIRD_PARTY_NOTICES.md").read_text(), re.M)}
rows = []
for line in (root / "requirements.lock").read_text().splitlines():
    name, version = line.split("==")
    d = metadata.distribution(name)
    license = d.metadata.get("License-Expression") or next(
        (x.split(" :: ")[-1] for x in d.metadata.get_all("Classifier", []) if x.startswith("License ::")),
        "See supplied notices",
    )
    assert d.version == version, "Installed runtime differs from lock: " + name
    # Keep qualified bundled-license annotations for an unchanged package version.
    label, license = existing.get((name, version), (name, license))
    rows.append(f"| {label} | {version} | {license} |")
    for f in d.files or []:
        if "dist-info" in str(f) and ("license" in str(f).lower() or "copying" in str(f).lower()):
            output = destination / "python" / name / str(f).split(".dist-info/")[-1]
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(d.locate_file(f), output)
lock = json.loads((root / "web/package-lock.json").read_text())
node_rows = []
for location, package in lock["packages"].items():
    if not location or package.get("dev"):
        continue
    name = location.removeprefix("node_modules/")
    node_rows.append(f"| {name} | {package['version']} | {package.get('license', 'See package notices')} |")
    source = root / "web" / location
    if not source.is_dir():
        continue  # Optional packages for other operating systems are not installed.
    for f in source.iterdir():
        if f.is_file() and any(word in f.name.lower() for word in ("license", "copying", "notice")):
            output = destination / "web" / name / f.name
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, output)
pdf = root / "web/node_modules/pdfjs-dist"
if pdf.is_dir():
    for item in pdf.rglob("LICENSE*"):
        if item.is_file():
            target = destination / "web/pdfjs-dist" / item.relative_to(pdf)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, target)
# Product-specific notices are maintained in the same document and must survive regeneration.
path = root / "THIRD_PARTY_NOTICES.md"
text = path.read_text()
for heading, entries in (("Python runtime", rows), ("Web runtime and fonts", node_rows)):
    section = "## " + heading + "\n\n| Package | Version | License |\n|---|---|---|\n" + "\n".join(entries) + "\n\n"
    text, count = re.subn(r"(?ms)^## " + re.escape(heading) + r"\n.*?(?=^## |\Z)", lambda _: section, text)
    assert count == 1, "Expected one runtime section: " + heading
path.write_text(text)
print("Runtime notices collected; product notices preserved.")

# Cargo metadata supplies exact pinned transitive crates, including their license files.

cargo = json.loads(subprocess.check_output([
    "cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", "x86_64-unknown-linux-musl",
    "--manifest-path", str(root / "updater/Cargo.toml"),
], text=True))
crate_rows = []
for package in sorted(cargo["packages"], key=lambda item: (item["name"], item["version"])):
    if not package["source"]:
        continue
    folder = Path(package["manifest_path"]).parent
    candidates = [p for p in folder.iterdir() if p.is_file() and p.name.lower().startswith(("license", "licence", "copying", "notice", "copyright"))]
    if package.get("license_file"):
        candidates.append(folder / package["license_file"])
    files = []
    for source in sorted(set(candidates)):
        assert source.resolve().is_relative_to(folder.resolve())
        target = destination / "updater" / (package["name"] + "-" + package["version"]) / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files.append({"path": str(target.relative_to(destination / "updater")), "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    assert files, "Missing crate notice: " + package["name"]
    crate_rows.append({"name": package["name"], "version": package["version"], "license": package["license"], "files": files})
(destination / "updater/index.json").write_text(json.dumps(crate_rows, indent=2) + "\n")
print(f"Collected updater notices: {len(crate_rows)} pinned crates.")
