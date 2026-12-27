"""Collect exact-version upstream Go license texts from the concrete image inventory.

Evidence only: missing upstream modules and dirty main-module versions stay open.
No downloaded code is extracted or executed.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import re
import urllib.request
import zipfile


def escaped(value):
    return "".join("!" + c.lower() if c.isupper() else c for c in value)


def collect(module, destination):
    name, version = module
    result = dict(name=name, version=version, notices=[])
    direct = None
    if name == "stdlib" and re.fullmatch(r"go[0-9]+\.[0-9]+\.[0-9]+", version):
        direct = "https://raw.githubusercontent.com/golang/go/" + version + "/LICENSE"
    elif name == "github.com/tianon/gosu" and version == "v1.19.0":
        direct = "https://raw.githubusercontent.com/tianon/gosu/1.19/LICENSE"
    # Lumen's own rest-server build (deploy/rest-server) carries no VCS stamp: (devel), source v0.14.0.
    elif name == "github.com/restic/rest-server" and version in ("v0.14.0+dirty", "(devel)"):
        direct = "https://raw.githubusercontent.com/restic/rest-server/v0.14.0/LICENSE"
    if direct:
        try:
            with urllib.request.urlopen(direct, timeout=30) as response:
                content = response.read(1024**2 + 1)
            if len(content) > 1024**2:
                raise ValueError("Notice too large")
            checksum = hashlib.sha256(content).hexdigest()
            path = destination / (checksum + ".txt")
            path.write_bytes(content)
            return {
                **result,
                "source": direct,
                "notices": [dict(file=path.name, sha256=checksum)],
                "status": "dirty-build-reference-only" if "+dirty" in version or version == "(devel)" else "texts-collected",
            }
        except Exception:
            return {**result, "source": direct, "status": "download-unavailable"}
    if (
        not re.fullmatch(r"[A-Za-z0-9._~!/-]+", name)
        or not re.fullmatch(r"v[A-Za-z0-9.+-]+", version)
        or "+dirty" in version
    ):
        return {**result, "status": "upstream-coordinate-unresolved"}
    url = "https://proxy.golang.org/" + escaped(name) + "/@v/" + escaped(version) + ".zip"
    result["source"] = url
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            raw = response.read(64 * 1024**2 + 1)
        if len(raw) > 64 * 1024**2:
            raise ValueError("Archive too large")
        result["archive_sha256"] = hashlib.sha256(raw).hexdigest()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            total = 0
            if len(archive.infolist()) > 20000:
                raise ValueError("Too many archive entries")
            for member in archive.infolist():
                if member.file_size > 1024**2 or member.is_dir():
                    continue
                leaf = Path(member.filename).name.lower()
                if not (leaf.startswith(("license", "licence", "copying", "notice"))):
                    continue
                content = archive.read(member)
                total += len(content)
                if total > 8 * 1024**2 or len(result["notices"]) >= 200:
                    raise ValueError("Too many notices")
                checksum = hashlib.sha256(content).hexdigest()
                path = destination / (checksum + ".txt")
                path.write_bytes(content)
                result["notices"].append(dict(path=member.filename, file=path.name, sha256=checksum))
        result["status"] = "texts-collected" if result["notices"] else "no-notice-found"
    except Exception:
        result["status"] = "download-unavailable"
    return result


def vendored(module, destination, source, origin, modules):
    """The same from the unpacked source archive of a program that was built with the modules it vendors."""
    name, version = module
    result = dict(name=name, version=version, source=origin, notices=[])
    # A module that is part of the source tree itself ("(devel)") comes under its license.
    folder = source if version == "(devel)" else source / "vendor" / name
    inner = [source / "vendor" / other for other, _ in modules if other.startswith(name + "/")]
    for path in sorted(folder.glob("*") if version == "(devel)" else folder.rglob("*")):
        if not path.name.lower().startswith(("license", "licence", "copying", "notice")) or path.is_symlink():
            continue
        if not path.is_file() or any(path.is_relative_to(other) for other in inner):
            continue
        content = path.read_bytes()
        checksum = hashlib.sha256(content).hexdigest()
        target = destination / (checksum + ".txt")
        target.write_bytes(content)
        member = path.relative_to(source).as_posix()
        result["notices"].append(dict(path=member, file=target.name, sha256=checksum))
    result["status"] = "texts-collected" if result["notices"] else "no-notice-found"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=Path(".runtime/image-sbom"))
    parser.add_argument("--output", type=Path, default=Path(".runtime/go-notices"))
    parser.add_argument("--build-info", type=Path, action="append", default=[], help="go version -m output for a built binary")
    parser.add_argument("--vendor", type=Path, help="Unpacked source archive with a vendor folder; nothing is downloaded, and only modules the manifest lacks are added")
    parser.add_argument("--vendor-origin", default="", help="Where that archive came from")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    modules = set()
    for path in args.build_info:
        lines = path.read_text().splitlines()
        if lines and re.search(r"\bgo[0-9]+\.[0-9]+\.[0-9]+", lines[0]):
            modules.add(("stdlib", re.search(r"\bgo[0-9]+\.[0-9]+\.[0-9]+", lines[0])[0]))
        for line in lines:
            parts = line.split()
            if len(parts) >= 3 and parts[0] == "dep":
                modules.add((parts[1], parts[2]))
    for path in args.inventory.glob("*.syft.json"):
        for item in json.loads(path.read_text())["artifacts"]:
            if item["type"] == "go-module":
                modules.add((item["name"], item["version"]))
    if args.vendor:
        known = json.loads((args.output / "manifest.json").read_bytes())["modules"]
        seen = {(r["name"], r["version"]) for r in known}
        results = sorted(known + [vendored(m, args.output, args.vendor, args.vendor_origin, modules)
                                  for m in modules - seen], key=lambda r: (r["name"], r["version"]))
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda item: collect(item, args.output), sorted(modules)))
    manifest = dict(
        scope="License evidence for inventoried Go modules; not legal clearance or an exact-source assertion for dirty binaries.",
        modules=results,
    )
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        len(results),
        "modules;",
        sum(r["status"] == "texts-collected" for r in results),
        "with upstream notices;",
        sum(r["status"] != "texts-collected" for r in results),
        "unresolved",
    )


if __name__ == "__main__":
    main()
