#!/usr/bin/env python3
"""Create a small source-free installation package for fixed container images.

Without a command: package and sign images that are already published (--api-image, --web-image, --code-runtime-image,
--rest-image, --updater-image: each a name@sha256:digest in one registry). The package is made from a clean export of
HEAD like the one of `build`; the call ends with an error if the tree is not clean or if an image that is on this machine
carries the label of another revision. For images that may be published:
  build    --output DIR [--registry R] --photo-models DIR --channel URL --public-key FILE --deny FILE [--only NAME] [--use-cache]
           builds from a clean export of HEAD and stops at the first image or package the check refuses;
           the source address is the `Source:` line of licenses/SOURCE.txt, the one place of it.
           The package brings its update channel (the address of release.json) and the public key of the signature:
           both are inputs of this build, nowhere else in the source. The registry (default: REGISTRY below, the one
           place of it in the source) holds every image of the package, the database image too.
  check    --deny FILE TARGET...   images, packages, files or folders
  sources  --output DIR [--list-only] IMAGE...   the source package set of the GPL/LGPL/MPL system packages in the
           final images (read from the images, fetched from the package sources of their own distribution);
           ends with an error if a version cannot be had, naming it MISSING in packages.txt
  sources-image --output DIR --tag NAME [--tag NAME...]   builds the checked set into a FROM scratch image (an OCI
           artifact) of layers of at most about 400 MB (a registry ends the upload of a longer one), under every NAME
           (the revision of the release and `latest`: the source offer names the image without a tag); pushing it is a
           separate step

The database image and the one of the meeting service (LiveKit) are not built here. DB and deploy/container/compose.yaml
name the unchanged upstream images; an installation loads their copies in the registry of the other images, so that it
downloads from that one registry only. Before the first release with such an image its copy has to be made once, by hand
(not done by this tool):
  docker buildx imagetools create --tag REGISTRY/postgres:18.7-bookworm postgres:18.7-bookworm@sha256:<digest of DB>
  docker buildx imagetools inspect REGISTRY/postgres:18.7-bookworm    # must show exactly the digest of DB
and the same for livekit/livekit-server with the tag and digest in compose.yaml (REGISTRY/livekit-server:TAG), then set
the packages to public like the other images and give both to `sources`. Not `docker pull` and `docker push`: that writes
a new manifest with another digest (seen in the installation check). The copies are named by that digest: a copy with a
different digest makes every installation fail with "manifest unknown" (the meeting one: Lumen runs without meetings).
"""

import argparse
import base64
import bz2
import gzip
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlsplit
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
# The registry of the images, the one place of its address. An operator who builds for another registry passes --registry.
REGISTRY = "ghcr.io/ativaro"
DB = "postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402"

LICENSE_ID = "AGPL-3.0-only"
# Package key: published name, Dockerfile, build context.
IMAGES = {
    "api": ("lumen-server-api", "deploy/Dockerfile", "."),
    "code_runtime": ("lumen-code-runtime", "deploy/Dockerfile.code-runtime", "."),
    "web": ("lumen-server-web", "deploy/Dockerfile.web", "."),
    "rest": ("lumen-rest-server", "deploy/rest-server/Dockerfile", "."),
    "updater": ("lumen-server-updater", "deploy/Dockerfile.updater", "."),
}
PHOTO_PINS = "deploy/photo-models.sha256"
# What the package brings for its updates; the update service (updater/src/runtime.rs) reads these two files.
UPDATE_SOURCE, UPDATE_KEY = "update-source.json", "release.pub"
ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")

# What a published artifact must not carry. This script is part of the published source, so internal and
# personal strings are not written here: they come from a deny file outside the repository.
AGENT_TEXT = ("co-authored-by:", "generated with claude", "generated with [claude", "generated with codex",
              "generated with [codex")
AGENT_FILES = {"agents.md", "claude.md"}
AGENT_FOLDERS = {".claude", ".codex", ".cursor", ".opencode", ".git", "tasks"}
# The engine's program holds a part under other people's terms: it is in no published image. Lumen fetches it from its
# makers at run time (rust/src/engine_program.rs).
ENGINE = "usr/local/bin/opencode"
ENVELOPE = {"index.json", "manifest.json", "repositories", "oci-layout"}  # of `docker image save`, never pushed


IMAGE = r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*@sha256:[a-f0-9]{64}"


BRIDGE_ROLES = {"proton_mail", "proton_dav"}


def validate(images, revision):
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("A fixed source revision is required")
    # The update service is one of them: it replaces itself with the one the signed release names.
    core = {"api", "web", "db", "rest", "code_runtime", "updater"}
    if set(images) not in (core, core | BRIDGE_ROLES) or any(
        not re.fullmatch(IMAGE, v) for v in images.values()
    ):
        raise ValueError("All images must use immutable SHA-256 digests")
    # One registry holds every image of a release, the database and backup images too: nothing comes from Docker Hub.
    registry = images["api"].rsplit("/", 1)[0]
    if any(not image.startswith(registry + "/") for image in images.values()):
        raise ValueError("Every image must come from the registry of the api image: " + registry)


def update_files(channel, public_key, registry):
    """The two files of a package that tell its update service where the signed release list is, which registry
    holds the images and which public key every release has to be signed with."""
    url = urlsplit(channel)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("The update channel needs an https address without credentials, query or fragment")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:_-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*", registry):
        raise ValueError("The registry of the images needs the form host/name")
    text = "".join(line for line in Path(public_key).read_text().splitlines() if not line.startswith("---"))
    der = base64.b64decode(text, validate=True)
    if len(der) != 44 or der[:12] != ED25519_SPKI:
        raise ValueError("An Ed25519 public key (PEM) is required")
    return {
        UPDATE_SOURCE: (json.dumps(dict(channel=channel, registry=registry), indent=2, sort_keys=True) + "\n").encode(),
        UPDATE_KEY: ("-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(der).decode() + "\n-----END PUBLIC KEY-----\n").encode(),
    }


def db_image(registry):
    """The database image, copied unchanged next to the Lumen images: one registry, no Docker Hub for the installation."""
    return registry + "/" + DB


class Rewound:
    """A stream whose first bytes were already read to tell what it is."""

    def __init__(self, head, raw):
        self.head, self.raw = head, raw

    def read(self, size=-1):
        if size is None or size < 0:
            data, self.head = self.head + self.raw.read(), b""
        elif self.head:
            data, self.head = self.head[:size], self.head[size:]
        else:
            data = self.raw.read(size)
        return data


def decompressor(head):
    if head.startswith(b"\x1f\x8b"):
        return lambda stream: gzip.GzipFile(fileobj=stream)
    if head.startswith(b"\xfd7zXZ\x00"):
        return lzma.LZMAFile
    if re.match(rb"BZh[1-9]1AY&SY", head):
        return bz2.BZ2File
    if head.startswith(b"\x28\xb5\x2f\xfd"):
        from compression import zstd  # Python 3.14

        return zstd.ZstdFile
    return None


def named(path, folder):
    parts = [part.removeprefix(".wh.").lower() for part in path.split("/") if part not in ("", ".")]
    if parts and parts[-1] in AGENT_FILES:
        return "agent file"
    if AGENT_FOLDERS.intersection(parts if folder else parts[:-1]):
        return "agent folder"
    return None


def walk(raw, where, deny, hits, envelope=False):
    """Look at one stream; compressed data and archives are opened, however deep they are nested."""
    head = b""
    while len(head) < 512 and (more := raw.read(512 - len(head))):
        head += more
    stream = Rewound(head, raw)
    words = deny + [word.encode() for word in AGENT_TEXT]

    def entry(name, link, folder, content):
        inner = name.removeprefix("./").strip("/")
        spot = where + "!" + inner if where else inner
        if rule := named(inner, folder):
            hits.add(spot + ": " + rule)
        if inner == ENGINE:
            hits.add(spot + ": OpenCode, which is not passed on")
        text = (inner + "\0" + link).lower().encode(errors="surrogateescape")
        hits.update(spot + ": " + word.decode() for word in deny if word in text)
        if content:
            walk(content, spot, deny, hits)

    try:
        if opener := decompressor(head):
            return walk(opener(stream), where, deny, hits)
        if head[257:262] == b"ustar":
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                for item in archive:
                    if envelope and item.name in ENVELOPE:
                        continue
                    entry(item.name, item.linkname, item.isdir(), archive.extractfile(item) if item.isfile() else None)
            return
        if head.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(stream.read())) as archive:
                for item in archive.infolist():
                    with archive.open(item) as content:
                        entry(item.filename, "", item.is_dir(), None if item.is_dir() else content)
            return
        keep, tail, found = max(map(len, words)) - 1, b"", set()
        while chunk := stream.read(1 << 20):
            data = tail + chunk.lower()
            found.update(word for word in words if word in data)
            tail = data[-keep:]
        hits.update(where + ": " + word.decode() for word in found)
    except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError, zlib.error, lzma.LZMAError, RuntimeError):
        # What cannot be opened cannot be cleared.
        hits.add(where + ": unreadable")


def deny_list(path):
    lines = [line.strip() for line in Path(path).read_text().splitlines()]
    words = [line for line in lines if line and not line.startswith("#")]
    if not words:
        raise ValueError("The deny file names nothing")
    if str(Path.home()).startswith("/home/"):
        words.append(str(Path.home()))
    return [word.lower().encode() for word in words]


def check(target, deny):
    """Every layer (deleted files too), the image description with its build history, or every member of a
    package, file or folder. Returns the hits; an empty list clears the target."""
    hits = set()
    path = Path(target)
    if path.is_dir():
        for item in sorted(path.rglob("*")):
            inner = str(item.relative_to(path))
            if rule := named(inner, item.is_dir()):
                hits.add(inner + ": " + rule)
            if item.is_file() and not item.is_symlink():
                with item.open("rb") as stream:
                    walk(stream, inner, deny, hits)
    elif path.is_file():
        with path.open("rb") as stream:
            walk(stream, "", deny, hits)
    else:
        with subprocess.Popen(["docker", "image", "save", str(target)], stdout=subprocess.PIPE) as save:
            walk(save.stdout, "", deny, hits, envelope=True)
            while save.stdout.read(1 << 20):
                pass
        if save.returncode:
            raise ValueError("Cannot read the image " + str(target))
    return sorted(hits)


def refuse(target, deny):
    hits = check(target, deny)
    for hit in hits[:200]:
        print("REFUSED " + hit, file=sys.stderr)
    if hits:
        raise SystemExit(f"{target}: {len(hits)} findings, nothing may be published")
    print(f"checked, no findings: {target}", flush=True)


def photo_state(folder, root=ROOT):
    """The fixed photo models: exactly the files of deploy/photo-models.sha256, nothing else."""
    folder = Path(folder).resolve()
    expected = dict(line.split("  ")[::-1] for line in (root / PHOTO_PINS).read_text().splitlines())
    found = {}
    for item in folder.rglob("*"):
        if item.is_symlink() or item.is_file():
            with item.open("rb") as stream:
                found[str(item.relative_to(folder))] = hashlib.file_digest(stream, "sha256").hexdigest()
    if found != expected:
        raise ValueError("The photo models differ from " + PHOTO_PINS + ": " + str(folder))
    return folder


def source_notice(text, revision):
    """The notice of the source tree with the revision of this build under its `Source:` line, and the address."""
    found = re.search(r"^(Source:\s+(https://\S+))\n", text, re.M)
    if not found:
        raise ValueError("licenses/SOURCE.txt names no https address on its line `Source:`")
    return text.replace(found[1] + "\n", found[1] + "\nRevision:  " + revision + "\n", 1), found[2]


def source_label(address):
    """On every image that is published: GitHub links a package to its repository by this label. Display only."""
    return "org.opencontainers.image.source=" + address


def clean_revision():
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip():
        raise SystemExit("Commit the scoped source before packaging")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()


def export_source(output, revision):
    """A clean export of HEAD in output/source with the revision under the `Source:` line of its notice: the one tree
    that every image and every package is made from, whichever way. Returns the folder and the source address."""
    export = Path(output) / "source"
    export.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(subprocess.check_output(["git", "archive", "HEAD"], cwd=ROOT))) as archive:
        archive.extractall(export, filter="data")
    notice, source_url = source_notice((export / "licenses/SOURCE.txt").read_text(), revision)
    (export / "licenses/SOURCE.txt").write_text(notice)
    return export, source_url


REVISION_LABEL = "org.opencontainers.image.revision"  # which `build` puts on every image of Lumen but the backup one


def image_revision(image):
    """The revision label of an image that is on this machine (looked up by its digest), else None: not here, or none."""
    digest = image.rpartition("@")[2]
    if not re.fullmatch("sha256:[a-f0-9]{64}", digest):
        return None
    try:
        found = subprocess.run(["docker", "image", "inspect", "--format", '{{index .Config.Labels "' + REVISION_LABEL + '"}}', digest],
                               capture_output=True, text=True)
    except OSError:
        return None
    return None if found.returncode else found.stdout.strip() or None


def check_revision(revision, images):
    """The images of a release come from the tree that signs it. Those on this machine tell their revision; one that is
    not here cannot be asked (that is named), the others count."""
    unchecked = []
    for role, image in images.items():
        found = image_revision(image)
        if found is None:
            unchecked.append(role)
        elif found != revision:
            raise SystemExit(f"The {role} image was built from revision {found}, but this tree is {revision}")
    if unchecked:
        print("Revision of these images not checked (not on this machine, or without label): " + ", ".join(unchecked), file=sys.stderr)


def build(output, registry, photo_models, channel, public_key, deny, only=(), use_cache=False):
    """Images that may be published: a clean export of HEAD, each image checked, then the checked package."""
    revision = clean_revision()
    photo_models = photo_state(photo_models)
    update_files(channel, public_key, registry)  # before anything is built: an unusable address or key stops here
    output = Path(output).resolve()
    export, source_url = export_source(output, revision)
    built = {}
    for key in only or IMAGES:
        name, dockerfile, context = IMAGES[key]
        tag = f"{registry}/{name}:{revision[:12]}"
        command = ["docker", "build", "--provenance=false", "-t", tag, "-f", str(export / dockerfile)]
        if not use_cache:
            command.append("--no-cache")
        command += ["--label", source_label(source_url)]
        if key != "rest":  # an upstream program; its Dockerfile names its own revision and license
            for label, value in (("revision", revision), ("licenses", LICENSE_ID)):
                command += ["--label", f"org.opencontainers.image.{label}={value}"]
        if key == "api":
            command += ["--build-context", f"photo-models={photo_models}"]
        if key in ("api", "code_runtime"):
            command += ["--build-arg", "LUMEN_ENGINE=fetched"]  # OpenCode is not passed on (ENGINE above).
        subprocess.run(command + [str(export / context)], check=True)
        refuse(tag, deny)
        digest = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag], text=True).strip()
        built[key] = f"{registry}/{name}@{digest}"
    print(json.dumps(built, indent=2))
    if set(built) != set(IMAGES):
        return
    result = pack(output / "package", dict(built, db=db_image(registry)), revision, root=export,
                  update_source=(channel, public_key))
    refuse(result["archive"], deny)
    print(json.dumps(result))


# What an image holds under GPL, LGPL, MPL, CDDL or EPL (a package without a copyright file counts too): Debian as
# "binary source version copyleft" per package, Alpine as its package database.
LIST_PACKAGES = r"""
if command -v dpkg-query >/dev/null; then
 echo debian
 dpkg-query -W -f='${Package} ${source:Package} ${source:Version}\n' | while read -r package source version; do
  notice=/usr/share/doc/$package/copyright
  if [ ! -f "$notice" ] || grep -qE 'GPL|MPL-|Mozilla Public|CDDL|EPL-|Eclipse Public' "$notice"; then copyleft=1; else copyleft=0; fi
  echo "$package $source $version $copyleft"
 done
else
 echo alpine
 cat /lib/apk/db/installed
fi
"""
# Run in the image itself, which knows its package sources and their keys; it reads its packages from stdin, one per
# line ("source=version", Alpine: "origin=version commit"), and keeps in /out/.status a MISSING line for each package it
# could not get in exactly that version, and the bytes the container received.
FETCH_START = r"""
trap 'echo "RECEIVED $(sed -n "s/^ *eth0: *\([0-9]*\).*/\1/p" /proc/net/dev)" >> /out/.status; chown -R @OWNER@ /out' EXIT
cd /out
"""
FETCH_PACKAGES = {
    "debian": r"""
sed -i 's/^Types: deb$/Types: deb-src/' /etc/apt/sources.list.d/*.sources 2>/dev/null
sed -i 's/^deb /deb-src /' /etc/apt/sources.list /etc/apt/sources.list.d/*.list 2>/dev/null
apt-get update -qq || exit 1
while read -r package; do
 apt-get source --download-only -qq -o APT::Sandbox::User=root "$package" || echo "MISSING $package" >> .status
done
""",
    "alpine": r"""
apk add --no-cache -q abuild || exit 1
while read -r package commit; do
 name=${package%%=*}; version=${package#*=}; folder=$name-$version
 mkdir -p "$folder"
 for part in main community; do
  wget -qO- "https://gitlab.alpinelinux.org/alpine/aports/-/archive/$commit/aports-$commit.tar.gz?path=$part/$name" |
   tar xz -C "$folder" --strip-components=3 2>/dev/null && [ -f "$folder/APKBUILD" ] && break
 done
 (cd "$folder" && . ./APKBUILD && [ "$pkgver-r$pkgrel" = "$version" ] && SRCDEST="$PWD/sources" abuild -F fetch verify) ||
  { rm -rf "$folder"; echo "MISSING $package $commit" >> .status; }
done
""",
}
DOCKER_RUN = ["docker", "run", "--rm", "--pull=never", "--user", "0", "--entrypoint", "sh"]  # only the image built here


def source_packages(family, text):
    """The source packages ("source=version", Alpine "origin=version commit") behind the packages a listing names."""
    found = set()
    if family == "debian":
        for line in text.splitlines():
            binary, source, version, copyleft = line.split()
            if copyleft == "1":
                found.add(f"{source}={version}")
    else:
        for block in text.split("\n\n"):
            field = {line[0]: line[2:] for line in block.splitlines() if line[1:2] == ":"}
            if re.search("GPL|MPL|CDDL|EPL", field.get("L", "")):
                found.add(f"{field.get('o', field['P'])}={field['V']} {field.get('c', '')}".strip())
    return sorted(found)


def package_list(lines, missing):
    return "".join(line + (" MISSING" if line in missing else "") + "\n" for line in lines)


def checksums(folder):
    text = ""
    for path in sorted(path for path in folder.rglob("*") if path.is_file() and path.name != "SHA256SUMS"):
        with path.open("rb") as file:
            text += hashlib.file_digest(file, "sha256").hexdigest() + "  " + path.relative_to(folder).as_posix() + "\n"
    return text


def list_in_image(image):
    out = subprocess.run(DOCKER_RUN + ["--network=none", image, "-c", LIST_PACKAGES], check=True, capture_output=True, text=True)
    family, text = out.stdout.split("\n", 1)
    return family, text


def fetch_in_image(image, family, lines, folder):
    """Fetch the given source packages into folder in a throwaway container of the image: (the missing ones, bytes received)."""
    folder.mkdir(parents=True, exist_ok=True)
    script = (FETCH_START + FETCH_PACKAGES[family]).replace("@OWNER@", f"{os.getuid()}:{os.getgid()}")
    subprocess.run(DOCKER_RUN + ["-i", "--volume", f"{folder}:/out", image, "-c", script],
                   input="".join(line + "\n" for line in lines), text=True, check=True)
    status = folder / ".status"
    rows = status.read_text().splitlines()
    status.unlink()
    return ({row.split(" ", 1)[1] for row in rows if row.startswith("MISSING ")},
            sum(int(row.split()[1]) for row in rows if row.startswith("RECEIVED ")))


def sources(output, images, list_only=False):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    wanted, done, missing, received = {}, {}, set(), 0  # image -> lines; family -> lines asked for; missing; bytes
    for image in images:
        family, text = list_in_image(image)
        lines = wanted[image.split("@")[0].rsplit("/", 1)[-1].replace(":", "_")] = source_packages(family, text)
        print(f"{image}: {len(lines)} source packages ({family})", flush=True)
        asked = done.setdefault(family, set())
        # One pool per family: a package that two images share is fetched once.
        todo = [line for line in lines if line not in asked]
        asked.update(todo)
        if todo and not list_only:
            gone, count = fetch_in_image(image, family, todo, output / family)
            missing |= gone
            received += count
    for name, lines in wanted.items():
        (output / name).mkdir()
        (output / name / "packages.txt").write_text(package_list(lines, missing))
    (output / "SHA256SUMS").write_text(checksums(output))
    size = sum(path.stat().st_size for path in output.rglob("*") if path.is_file())
    print(f"{sum(len(done[family]) for family in done)} source packages in {size / 1e6:.1f} MB, "
          f"{received / 1e6:.1f} MB received by the containers, {len(missing)} MISSING", flush=True)
    for line in sorted(missing):
        print("MISSING " + line, file=sys.stderr)
    if missing:
        raise SystemExit(f"{len(missing)} source packages could not be fetched in the version of the image")


def check_set(folder):
    """A set that SHA256SUMS describes completely and that names no package as missing."""
    sums = [line.split("  ", 1) for line in (folder / "SHA256SUMS").read_text().splitlines()]
    if checksums(folder) != "".join(f"{digest}  {name}\n" for digest, name in sums):
        raise SystemExit("The files do not match SHA256SUMS")
    if any(line.endswith(" MISSING") for path in folder.glob("*/packages.txt") for line in path.read_text().splitlines()):
        raise SystemExit("The set has missing source packages")


LAYER_BYTES, MAX_LAYERS = 400_000_000, 60  # ghcr.io ends the upload of one layer after 10 minutes: 400 MB need 5.4 Mbit/s


def layer_groups(sizes):
    """The files of a set (path -> bytes) in the order of their paths, cut into layers of at most LAYER_BYTES. A file is
    never cut; one above the limit gets a layer of its own."""
    groups, used = [], 0
    for path in sorted(sizes):
        if not groups or used and used + sizes[path] > LAYER_BYTES:
            groups.append([])
            used = 0
        groups[-1].append(path)
        used += sizes[path]
    if len(groups) > MAX_LAYERS:
        raise SystemExit(f"The set would need {len(groups)} layers of {LAYER_BYTES // 10**6} MB, more than {MAX_LAYERS}")
    return groups


def sources_image(output, *tags):
    """The checked set as a FROM scratch image, one layer per group of layer_groups; every tag names the same image."""
    output = Path(output).resolve()
    check_set(output)
    groups = layer_groups({path.relative_to(output).as_posix(): path.stat().st_size for path in output.rglob("*") if path.is_file()})
    # The build context: one folder per layer, the files linked into it (a copy only where a link is impossible).
    with tempfile.TemporaryDirectory(prefix=".layers-", dir=output.parent) as context:
        for number, group in enumerate(groups):
            for name in group:
                target = Path(context) / f"L{number:02d}" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(output / name, target)
                except OSError:
                    shutil.copy2(output / name, target)
        recipe = "FROM scratch\n" + "".join(f"COPY L{number:02d} /\n" for number in range(len(groups)))
        address = source_notice((ROOT / "licenses/SOURCE.txt").read_text(), "")[1]
        subprocess.run(["docker", "build", "--provenance=false", "--label", source_label(address),
                        *(a for tag in tags for a in ("-t", tag)), "-f", "-", context], input=recipe.encode(), check=True)


def tool(arguments):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build")
    for name in ("--output", "--photo-models", "--channel", "--public-key", "--deny"):
        b.add_argument(name, required=True)
    b.add_argument("--registry", default=REGISTRY)
    b.add_argument("--only", action="append", choices=list(IMAGES), default=[])
    b.add_argument("--use-cache", action="store_true", help="for trials; a release builds every step anew")
    c = commands.add_parser("check")
    c.add_argument("--deny", required=True)
    c.add_argument("targets", nargs="+")
    s = commands.add_parser("sources")
    s.add_argument("--output", required=True)
    s.add_argument("--list-only", action="store_true")
    s.add_argument("images", nargs="+")
    i = commands.add_parser("sources-image")
    i.add_argument("--output", required=True, help="the folder `sources` made")
    i.add_argument("--tag", required=True, action="append", help="a name of the image; give it twice for two names, e.g. the revision and latest")
    a = p.parse_args(arguments)
    if a.command == "build":
        build(a.output, a.registry, a.photo_models, a.channel, a.public_key, deny_list(a.deny), a.only, a.use_cache)
    elif a.command == "check":
        for target in a.targets:
            refuse(target, deny_list(a.deny))
    elif a.command == "sources":
        sources(a.output, a.images, a.list_only)
    else:
        sources_image(a.output, *a.tag)


def write_package(archive, files):
    with tarfile.open(archive, "w:gz") as output:
        for name, data in files.items():
            info = tarfile.TarInfo("lumen-server/" + name)
            info.size = len(data)
            info.mode = 0o755 if name in ("lumen", "updates") else 0o644
            output.addfile(info, io.BytesIO(data))
    return hashlib.sha256(archive.read_bytes()).hexdigest()


def image_bytes(image):
    """(unpacked, kept) bytes of the image as this machine has it, None where it is not here. Docker's own image store
    holds the unpacked layers; containerd's keeps the packed ones beside them, which `inspect` counts there."""
    def ask(*command):
        return subprocess.check_output(["docker", *command, image], text=True, stderr=subprocess.DEVNULL)

    try:
        kept = int(ask("image", "inspect", "--format", "{{.Size}}"))
        return sum(map(int, ask("history", "--human=false", "--format", "{{.Size}}").split())), kept
    except (OSError, subprocess.CalledProcessError, ValueError):
        return None


def download_sizes(images, root=ROOT, measure=image_bytes):
    """The file `download-sizes` of a package: `./lumen` reads from it, before it loads anything, how much room that
    takes. One line per image that `install` and the update service load, and one for OpenCode, which Lumen loads itself."""
    lines = []
    for role in ("api", "web", "code_runtime", "db", "rest", "updater"):
        # The database image is not built here: this machine may have it under its upstream name, with the same digest.
        size = measure(images[role]) or (measure(DB) if role == "db" and images[role].endswith(DB.split("@")[1]) else None)
        if size:
            lines.append(f"{images[role]} {size[0]} {size[1]}")
        else:
            print(f"The {role} image is not on this machine: the installer will not count its size", file=sys.stderr)
    if not lines:
        return b""
    engine = json.loads((root / "deploy/engine/upstream.json").read_text())["release"]
    program = engine["archive_bytes"] + engine["binary_bytes"]
    lines.append(f"engine {program} {program}")
    return ("\n".join(lines) + "\n").encode()


def pack(destination, images, revision, release=None, root=ROOT, update_source=None):
    validate(images, revision)
    registry = images["api"].rsplit("/", 1)[0]
    source_files = update_files(*update_source, registry) if update_source else {}
    destination = Path(destination)
    destination.mkdir(mode=0o700, exist_ok=False)
    files = {
        name: (root / "deploy/container" / name).read_bytes()
        for name in ("compose.yaml", "lumen", "updates", "README.md")
    }
    files["README.md"] = files["README.md"].replace(b"../../docs/", b"docs/")
    for guide in ("docs/server-updates.md", "docs/server-recovery.md", "docs/storage.md"):
        files[guide] = (root / guide).read_bytes()
    if BRIDGE_ROLES <= images.keys():
        if not release:
            raise ValueError("Managed bridges require a signed release")
        files["docs/inbox-bridges.md"] = (root / "docs/inbox-bridges.md").read_bytes()
    for folder in ("updater", "updater-tools"):
        for path in (root / "licenses" / folder).rglob("*"):
            if path.is_file():
                files[str(path.relative_to(root))] = path.read_bytes()
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "licenses/SOURCE.txt", "licenses/SOURCE-OFFER.txt"):
        files[name] = (root / name).read_bytes()
    files.update(source_files)
    files["images.env"] = "".join(
        "LUMEN_" + name.upper() + "_IMAGE=" + image + "\n" for name, image in images.items()
    ).encode()
    files["updater.image"] = (images["updater"] + "\n").encode()
    if sizes := download_sizes(images, root):
        files["download-sizes"] = sizes
    if release:
        # The signed release this package installs; the update service then knows what is running.
        files["installed-release.json"] = release.encode()
    manifest = dict(
        format=1,
        revision=revision,
        images=images,
        files={name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    )
    files["release.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    archive = destination / ("lumen-server-" + revision[:12] + ".tar.gz")
    checksum = write_package(archive, files)
    # Published copies of install.sh accept exactly this one line, so no other file is listed here.
    (destination / "SHA256SUMS").write_text(checksum + "  " + archive.name + "\n")
    # A signed Docker package can also be made without a channel or verification key.
    # Only a complete release brings everything required to start the service in the chart.
    if release and source_files:
        chart = root / "deploy/charts/lumen-server"
        contents = {name: (chart / name).read_bytes() for name in
                    (".helmignore", "Chart.yaml", "README.md", "values.yaml", "values.schema.json")}
        for path in sorted((chart / "templates").rglob("*")):
            if path.is_file():
                contents[path.relative_to(chart).as_posix()] = path.read_bytes()
        contents.update(source_files)
        contents["installed-release.json"] = files["installed-release.json"]
        write_package(destination / "lumen-server-chart.tgz", contents)
    (destination / "release.json").write_bytes(files["release.json"])
    return dict(archive=str(archive), sha256=checksum, revision=revision, files=len(files))


def sign(images, revision, *, version, sequence, schema, expires, notes, signing_key, bridges=None):
    """Sign an image cohort; uploading to the private package registry is separate."""
    validate(images, revision)
    if not (0 < sequence < 2**63 and 0 < schema < 2**32 and expires > datetime.now(timezone.utc).timestamp()):
        raise ValueError("A positive sequence/schema and future expiry are required")
    if not (0 < len(version) <= 80 and len(notes) <= 8192):
        raise ValueError("Invalid release description")
    key = Path(signing_key)
    if not key.is_file() or key.is_symlink() or key.stat().st_mode & 0o077:
        raise ValueError("Use a private signing-key file (0600)")
    # Check Ed25519 before signing; another key algorithm is not an update trust anchor.
    public = subprocess.check_output(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"], stderr=subprocess.DEVNULL)
    if len(public) != 44 or public[:12] != bytes.fromhex("302a300506032b6570032100"):
        raise ValueError("An Ed25519 key is required")
    record = dict(format=2, sequence=sequence, version=version, revision=revision, schema=schema,
                  expires=expires, notes=notes, images=images)
    if bridges is not None or BRIDGE_ROLES <= images.keys():
        if (not isinstance(bridges, dict) or set(bridges) != BRIDGE_ROLES or not BRIDGE_ROLES <= images.keys()
                or images["proton_mail"] == images["proton_dav"]):
            raise ValueError("Both bridge images and their contracts are required")
        for item in bridges.values():
            if not (isinstance(item, dict) and set(item) == {"protocol", "storage", "version"}
                    and type(item["protocol"]) is int and item["protocol"] == 1
                    and type(item["storage"]) is int and 0 < item["storage"] < 2**32
                    and isinstance(item["version"], str) and re.fullmatch(r"[a-zA-Z0-9._+-]{1,64}", item["version"])):
                raise ValueError("Invalid bridge contract")
        record["bridges"] = bridges
    payload = json.dumps(record, sort_keys=True).encode()
    with tempfile.TemporaryDirectory(prefix="lumen-channel-") as folder:
        path = Path(folder) / "payload"
        path.write_bytes(payload)
        signature = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(path)], stderr=subprocess.DEVNULL)
    return json.dumps(dict(payload=base64.b64encode(payload).decode(), signature=base64.b64encode(signature).decode())) + "\n"


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    if arguments and arguments[0] in ("build", "check", "sources", "sources-image"):
        return tool(arguments)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--output", required=True)
    p.add_argument("--api-image", required=True)
    p.add_argument("--web-image", required=True)
    p.add_argument("--code-runtime-image", required=True)
    p.add_argument("--rest-image", required=True, help="the backup image `build` made (lumen-rest-server)")
    p.add_argument("--updater-image", required=True)
    p.add_argument("--version")
    p.add_argument("--sequence", type=int)
    p.add_argument("--schema", type=int)
    p.add_argument("--expires", type=int, help="UTC Unix time")
    p.add_argument("--notes-file", type=Path)
    p.add_argument("--bridges-file", type=Path, help="Managed mail and DAV images and compatibility contracts")
    p.add_argument("--signing-key", type=Path)
    p.add_argument("--channel", help="address of release.json; with --public-key the package brings its update source")
    p.add_argument("--public-key", type=Path)
    a = p.parse_args(arguments)
    revision = clean_revision()
    images = dict(api=a.api_image, web=a.web_image, code_runtime=a.code_runtime_image, rest=a.rest_image,
                  updater=a.updater_image, db=db_image(a.api_image.rsplit("/", 1)[0]))
    bridges = None
    if a.bridges_file:
        bridges = json.loads(a.bridges_file.read_text())
        if not (a.signing_key and isinstance(bridges, dict) and set(bridges) == BRIDGE_ROLES):
            p.error("Managed bridges require a signed pair")
        for role in BRIDGE_ROLES:
            component = bridges[role]
            if not isinstance(component, dict) or not isinstance(component.get("image"), str):
                p.error("Expected an immutable bridge image")
            images[role] = component.pop("image")
    signed = [a.version, a.sequence, a.schema, a.expires, a.notes_file, a.signing_key]
    if any(value is not None for value in signed) and not all(value is not None for value in signed):
        p.error("Signing requires version, sequence, schema, expires, notes-file and signing-key")
    if bool(a.channel) != bool(a.public_key):
        p.error("--channel and --public-key belong together")
    validate(images, revision)
    check_revision(revision, dict(api=a.api_image, web=a.web_image, code_runtime=a.code_runtime_image, updater=a.updater_image))
    release = None
    if a.signing_key:
        release = sign(images, revision, version=a.version, sequence=a.sequence, schema=a.schema, expires=a.expires, notes=a.notes_file.read_text(), signing_key=a.signing_key, bridges=bridges)
    with tempfile.TemporaryDirectory(prefix="lumen-package-") as folder:
        # The same tree as in `build`, notice with its revision included.
        export, _ = export_source(folder, revision)
        result = pack(a.output, images, revision, release, root=export, update_source=(a.channel, a.public_key) if a.channel else None)
    if release:
        (Path(a.output) / "release.json").write_text(release)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
