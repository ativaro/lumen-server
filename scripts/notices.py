"""Collect the installed distributions' notices without replacing their licenses."""

import importlib.metadata as metadata
import json
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
destination = root / "licenses"
destination.mkdir(exist_ok=True)
rows = []
for line in (root / "requirements.lock").read_text().splitlines():
    name, version = line.split("==")
    d = metadata.distribution(name)
    license = d.metadata.get("License-Expression") or next(
        (x.split(" :: ")[-1] for x in d.metadata.get_all("Classifier", []) if x.startswith("License ::")),
        "See supplied notices",
    )
    rows.append(f"| {name} | {version} | {license} |")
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
text = (
    """# Third-party notices — Lumen Server

Lumen-owned code uses the [Lumen EULA](LICENSE). Dependencies retain their own licenses; the EULA does not replace them. Their installed license texts are supplied in `licenses/` and in the original package distributions.

Psycopg is LGPL-3.0-only and remains an independently replaceable Python package. Source: https://github.com/psycopg/psycopg/tree/3.3.6 . No restriction in the Lumen EULA applies to modifying/replacing it or debugging those modifications. Python wheels and container base images also carry their own bundled dependency notices. This inventory is not a legal certification of a future redistributed binary bundle.

Docker services: PostgreSQL 18.3 (PostgreSQL License), Caddy 2.11.2 (Apache-2.0), rest-server 0.14.0 and restic 0.18.1 (BSD-2-Clause); OpenCode 1.18.34 (MIT). Unmodified upstream components are downloaded during the local build, not relicensed as Lumen. Official sources: https://github.com/postgres/postgres, https://github.com/caddyserver/caddy, https://github.com/restic/rest-server, https://github.com/restic/restic, https://github.com/anomalyco/opencode.

whisper.cpp 1.9.4 and its GGML code use MIT; source is pinned by SHA-256 during the image build. Its miniaudio decoder offers MIT-0 or Unlicense; the unchanged license block is supplied in `licenses/whisper.cpp/miniaudio-LICENSE.txt`. The optional small-q5_1 weights derive from OpenAI Whisper (MIT), are downloaded only on administrator request and remain separate from user recordings. Source and model digests are in `server/speech_model.py`; the MIT text is in `licenses/whisper.cpp/LICENSE` and `licenses/whisper-model/LICENSE`.

## Python runtime

| Package | Version | License |
|---|---|---|
"""
    + "\n".join(rows)
    + "\n\n## Web runtime and fonts\n\n| Package | Version | License |\n|---|---|---|\n"
    + "\n".join(node_rows)
    + "\n"
)
text += "\n## Lumen artwork and native connector\n\n`web/public/alpenlicht.png` is the existing Lumen Alpenlicht illustration\nfor Lumen Desktop. It is copied unchanged\nfrom `desktop/wallpapers/LumenAlpenlicht/contents/images/1672x941.png` in the\nLumen repository; the Lumen EULA and any earlier applicable MIT grants remain\nin force. See that repository's `desktop/CREDITS.md`.\n\nThe optional desktop pairing dialog uses the existing Lumen Desktop PySide6/Qt\nruntime. Its upstream LGPL/GPL/commercial terms and replacement/debugging rights\nremain unchanged. No Qt library is vendored into this server repository.\n"
text += "\n## Photo processing\n\nThe offline `lumen-media` command adapts JPEG/PNG thumbnail and EXIF functions\nfrom the user's Pictus project (revision `9c53210`). No Pictus web server,\ndatabase, AI models or face-recognition weights are included.\n\nLinked dependencies: Go 1.26.5 standard library (BSD-3-Clause),\n`github.com/disintegration/imaging` v1.6.2 (MIT),\n`github.com/rwcarlsen/goexif` v0.0.0-20190401172101-9e8deecbddbd (BSD-2-Clause),\nand `golang.org/x/image` v0.43.0 (BSD-3-Clause). Exact modules and checksums\nare in `media-tools/go.mod` and `go.sum`; original notices are supplied in\n`licenses/media-tools/`. The builder image is pinned in `deploy/Dockerfile`.\n"
(root / "THIRD_PARTY_NOTICES.md").write_text(text)
print("Runtime notices collected.")
