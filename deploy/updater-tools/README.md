# Executable tools in the Rust updater

The updater itself is Rust. It invokes narrowly selected Docker/Compose and
restic operations. These three upstream programs are rebuilt, rather than
copied from images whose bundled dependencies failed the container scan.

| Program | Source | Lumen build |
|---|---|---|
| Docker CLI | `docker/cli` v29.9.3 | `29.9.3-lumen.2` |
| Docker Compose | `docker/compose` v5.7.0 | `v5.7.0-lumen.3` |
| restic | `restic/restic` v0.19.1 | `0.19.1-lumen.3` |

`deploy/Dockerfile.updater` records the upstream archive SHA-256 values and the
pinned Go 1.27.4 builder. Each directory here holds the complete amended module
locks. `build-info.txt` records the modules in the resulting binary, not every
optional module in the upstream source tree. The original upstream archives,
amended locks and upstream notices accompany the image.

The gateway and these tools use Go 1.27.4 and the OpenTelemetry SDK and trace modules at 1.47.0. The gateway also uses the log SDK at 1.47.0. Regenerate the build reports from the binaries before regenerating the source inventory.

Security changes include klauspost/compress 1.20.2 for all three tools, x/net 0.62.0, the x/crypto fix commit
`v0.58.1-0.20261009181718-2f1f834330b2`, and for restic the corrected
go-jose 4.1.6, compression and OpenTelemetry dependencies. restic is built without
its optional self-update command and with its upstream `disable_grpc_modules`
tag. Lumen owns release installation; restic does not download replacement code.

The Go advisory for the old OpenPGP package is
[GO-2026-5932](https://pkg.go.dev/vuln/GO-2026-5932). The fixed module separates
that deprecated package; it is not linked into these programs. The amendment is
pinned to the published fix commit because the next tagged x/crypto release was
not available during qualification.

Verification in the Dockerfile runs the relevant upstream repository, crypto,
Compose and Docker CLI tests before building. Container scanning still applies
to every resulting image. `cargo audit` covers the statically linked Rust
dependencies separately; a container scanner alone does not establish their
absence of vulnerabilities. No CVE suppression list is added.

The final scan still reports **CVE-2026-85747 (Medium)** for the Docker CLI's
legacy `github.com/docker/distribution` v2.8.3 dependency. The upstream fix is
on the v3 line. Its vulnerable registry-manifest client is used by Docker's
`manifest` commands; Lumen's closed updater protocol does not expose them.
The updater downloads through Docker Engine's `ImagePull` operation. This is a
scoped reachability assessment, not a claim that the distributed CLI has no
finding. The finding remains in the scan output and is not suppressed.
[Upstream advisory](https://github.com/distribution/distribution/security/advisories/GHSA-685w-q87j-wqw3).

Regenerate the tool notices from the three binary reports with:

```sh
python3 scripts/collect_go_notices.py --output licenses/updater-tools \
  --build-info deploy/updater-tools/docker/build-info.txt \
  --build-info deploy/updater-tools/compose/build-info.txt \
  --build-info deploy/updater-tools/restic/build-info.txt
```
