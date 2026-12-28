# Dependencies, checksums and inventory

The server images contain no Python: their last stage starts with
`debian:bookworm-slim`, and there is no Python runtime lock any more
(`requirements.lock` and `requirements-hashed.txt` are gone). The photo models (analysis and editing) run in the Rust program
`lumen-photo-ai` with its own `rust/photo-ai/Cargo.lock`; so do the program for
SSH build machines `lumen-code-agent` (`rust/code-agent/Cargo.lock`) and the program of an
outpost `lumen-outpost` (`rust/outpost/Cargo.lock`). The notice texts
of their crates are checked and renewed by `scripts/program_notices.py`. Only the image build
still uses a hashed Python environment
(`deploy/photo-export-requirements-hashed.txt`, versions in
`deploy/photo-export-requirements.lock`) to convert the models to
ONNX in a build stage; it does not get into the image.
In the build stages, Docker installs only wheels with `--require-hashes`; an
unnoticed exchange of a package makes the build fail. After a deliberate
version change:

```sh
.venv/bin/python scripts/notices.py
.venv/bin/python scripts/sbom.py
```

Node uses the version- and integrity-bound
`package-lock.json` with `npm ci`. Base images are pinned by digest. Both
server images use the same unchanged OpenCode archive; the published images come without it, and a running server
loads that release from its makers (with the same checksums). The
[packaging step](../deploy/engine/README.md) checks the hashes of the archive and of the
executable file as well as the exact version, and creates a receipt.

`sbom/source.cdx.json` is a **source/build inventory**, validated against the CycloneDX 1.5 schema,
with web/Python packages, engine and base images. It contains
no accounts, provider configuration or personal data. Optional native
canvas packages are PDF.js build dependencies and not part of the browser
JavaScript. Complete operating system and binary inventories belong, when
ready-made containers are published later, additionally to every concrete image digest.
This source inventory does not replace them.

## Rust updater and bundled tools

`updater/Cargo.lock` binds the Rust dependencies. The updater runs statically
built in a scratch image. Docker CLI, Compose, restic and `kubectl` are rebuilt from
sources bound by SHA-256, with the verified module states in
`deploy/updater-tools/`; build information, the build recipe with the addresses
of the source archives and licence texts are included in the image. The changed tool versions carry
the suffix `lumen.1` (`kubectl`), `lumen.3` (Docker), `lumen.4` (Compose) or `lumen.5` (restic, with one small source change). Details and known scan findings are in
[deploy/updater-tools/README.md](../deploy/updater-tools/README.md).

`scripts/notices.py` adds the Rust licence texts under `licenses/updater/`.
`scripts/collect_go_notices.py --build-info` reads the actual Go build
information; their notices are under `licenses/updater-tools/`.
`scripts/sbom.py` includes these components in the source inventory. For every
finished updater image, an image scan and `cargo audit` are still needed as well.
A clean Rust audit does not replace the scan of the bundled Go tools.

Historical check of 2026-10-06: all 54 Python packages of that time were actually
downloaded with fixed hashes; the Docker API image was built with enforced hashes. `pip-audit` and
`npm audit --omit=dev` report no known vulnerabilities at the time of the check.
Audits must be repeated for every release. Licence texts stay separately
under `licenses/`; Lumen's own licence does not replace any terms of dependencies.

Sources: [PyPI release metadata](https://docs.pypi.org/api/json/),
[pip: secure installs](https://pip.pypa.io/en/stable/topics/secure-installs/),
[npm SBOM](https://docs.npmjs.com/cli/v11/commands/npm-sbom/).

## Concrete container images and historical inventories

`scripts/sbom_images.py --syft /path/to/syft` scans the Compose images that are
actually running, by their immutable image ID. It reads neither volumes
nor runtime configurations. API and worker share one inventory; web, PostgreSQL and
rest server get their own CycloneDX/Syft files. `manifest.json` binds all
files to the image IDs by SHA-256. Results under `.runtime/image-sbom/` are
release artefacts and must be delivered with the respective private release
as soon as its target is fixed.

Checked with [Syft 1.54.0](https://github.com/anchore/syft/releases/tag/v1.54.0),
Linux amd64 archive SHA-256
`54a87372498168b2d033e876fd41fa4e8035b872699e525a57046e1f2f09c860`.
The checking tool is not part of the Lumen runtime installation. The analysis at that time
found 159 API, 179 web, 151 DB and 41 rest packages; CycloneDX additionally lists
file components. The counts apply only to the checked images.

**Open limit** (images that carry OpenCode; the published ones do not): JavaScript dependencies embedded in the OpenCode/Bun binary
are not completely identified by Syft. The source inventory names the
pinned engine but does not replace a complete upstream bundle bill of materials.
Some Go packages provide no licence metadata. These gaps remain to be clarified before a
container release; a generated inventory is not a licence clearance.

## Source inventory for the switch to OpenCode 2

The [fixed source files](../deploy/engine/upstream.json) belong to the
[source state of OpenCode 2.6.7](https://github.com/anomalyco/opencode/tree/e78283a2217c8c7501c5b45a4687ab1781f8e8c2).
They describe the candidate for the shared client. Which engine is in the
server image follows from its build receipt. The program also carries its web
interface, a Rust program compiled to WebAssembly from `packages/desktop`; its
`Cargo.lock` is therefore one of the source files. The crates and their notice
texts are part of the [notice inventory](../licenses/opencode/manifest.json),
whose `missing` list names what has no text yet.

For an existing copy of the package data and a verified Syft scanner:

```sh
python3 scripts/sbom_upstream.py --source "$METADATEN" --syft "$SYFT"
```

The paths under `$METADATEN` correspond to the source tree. With `--source` there
is no download of missing files. Without this option, the script fetches the
fixed files from GitHub. It checks the version against the Rust client
and the SHA-256 values before the scan, and runs no build scripts it has read.
Syft gets only the verified files in an empty directory. On success,
both inventories are under `.runtime/image-sbom/` and the provenance record
under `.runtime/opencode-source-inventory/provenance.json`. A failed
run does not confirm any earlier results. The third-party notices and the
program actually delivered must be checked separately.

## Extended evidence · 2026-10-06

The four Compose images of that time were inventoried again by image ID.
In addition, `bun.lock`, package manifests and the build script of OpenCode v1.18.34
(commit `aec0b9a6d8898f68f923aaf08b7306d931fd9d76`) were read and documented
by SHA-256. From these, Syft recorded 2,214 npm packages. This is a conservative
**upstream source inventory** including build and workspace dependencies, still
not a byte-exact bill of materials of the finished Bun bundle. It is under
`.runtime/image-sbom/opencode-upstream.*`; provenance under
`.runtime/opencode-source-inventory/provenance.json`.

`scripts/collect_go_notices.py` collects version-bound licence and notice texts from
the Go module proxy without executing source code. Current run: 166 components,
164 with text evidence; rest server `v0.14.0+dirty` has only a marked
upstream reference text. The generated Caddy main module record is still not
resolved. Evidence and hashes are under `.runtime/go-notices/manifest.json`.
The texts have to be packaged together with concrete private image releases;
a mere licence identifier from the scanner is not enough for this.

Still open before a container publication are the exact bundle mapping
and notices for OpenCode/Bun and the two provenance limits named above. These
points are not marked as done or as licence-compliant across the board. (Published images have since come without
OpenCode.)

Sources: [OpenCode build script](https://github.com/anomalyco/opencode/blob/aec0b9a6d8898f68f923aaf08b7306d931fd9d76/packages/opencode/script/build.ts),
[Go licence](https://github.com/golang/go/blob/go1.26.0/LICENSE),
[Gosu 1.19](https://github.com/tianon/gosu/blob/1.19/LICENSE),
[Rest server 0.14.0](https://github.com/restic/rest-server/blob/v0.14.0/LICENSE)
(own build from `deploy/rest-server/Dockerfile`, upstream commit ad130de0). The module file
uses Go 1.26, golang.org/x/crypto v0.61.0 and golang.org/x/sys v0.51.0. The
Go source code stays unchanged. The main module reports `(devel)`.
