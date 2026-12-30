# Executable tools in the Rust updater

The updater itself is Rust. It invokes narrowly selected Docker/Compose and
restic operations. These five upstream programs are rebuilt, rather than
copied from images whose bundled dependencies failed the container scan.

| Program | Source | Lumen build |
|---|---|---|
| Docker CLI | `docker/cli` v29.9.3 | `29.9.3-lumen.3` |
| Docker Compose | `docker/compose` v5.7.0 | `v5.7.0-lumen.4` |
| restic | `restic/restic` v0.19.1 | `0.19.1-lumen.6` |
| rclone | `rclone/rclone` v1.76.1 | `v1.76.1-lumen.1` |
| kubectl | `kubernetes/kubernetes` v1.36.2 | `v1.36.2-lumen.1` |

The scratch image has no shell or signal utility. The Rust builder compiles `term.rs`
for this image. Its only operation is `kill -TERM` with a single positive child PID.
The backup pod uses it to let restic release its lock before the pod exits.

`rclone/main.go` registers just the SFTP and SMB clients, the restic stdio server and the commands for access checks. Build it with the pinned modules in this directory. The SFTP test server is a separate test fixture.
It also makes a file appear on a device under its name only once it is there in full: both backends write straight
onto the name, and restic cannot read a repository with half an index, which an interrupted upload would leave.
The updater test `an_interrupted_upload_leaves_a_storage_that_still_saves_and_restores` proves it; it runs with
`LUMEN_TEST_SFTPSERVER` (the test server program), `LUMEN_TEST_RCLONE` and `LUMEN_TEST_RESTIC`.

For the SMB round trip, use a disposable share, such as the throw-away server of `tests/samba` (share `backup`, user `fixture`, password from `SMB_PASSWORD`). Set `LUMEN_TEST_SMB` to the host, `LUMEN_TEST_SMB_SHARE`, `LUMEN_TEST_SMB_USER` and `LUMEN_TEST_SMB_PASSWORD` to its test settings and `LUMEN_TEST_RCLONE` and `LUMEN_TEST_RESTIC` to the absolute paths of the package tools. Optional variables are `LUMEN_TEST_SMB_PORT`, `LUMEN_TEST_SMB_FOLDER` and `LUMEN_TEST_SMB_DOMAIN`. Run `cargo test --locked --manifest-path updater/Cargo.toml smb_device_round_trip -- --nocapture`. The test creates a repository in a random subfolder and reads back a saved file. Without a test host the device check does not run.

Collect notices from the downloaded modules with `scripts/collect_go_notices.py --vendor` and the binary’s build information as for kubectl.

`kubectl` is what the service works with in a Kubernetes cluster. It is built from the release's own source archive,
in the workspace of that release. The vendored module copies of the archive are not used: the build downloads the
modules that this command and its two tests need and checks them against `go.sum`. The `go.mod` and `go.sum` here are
those of the root module with the `golang.org/x` modules raised to the versions of the three other tools.

`deploy/Dockerfile.updater` records the upstream archive SHA-256 values and the
pinned Go 1.27.5 builder. Each directory here holds the complete amended module
locks. `build-info.txt` records the modules in the resulting binary, not every
optional module in the upstream source tree. The image carries that recipe with
the addresses and checksums of the upstream archives, the amended locks, the
build reports and the upstream notices, but not the archives themselves.

The gateway and these tools use Go 1.27.5; the gateway, the Docker CLI, Compose and restic use the OpenTelemetry SDK and
trace modules at 1.47.0. The gateway also uses the log SDK at 1.47.0. Regenerate the build reports from the binaries before regenerating the source inventory.

Security changes include klauspost/compress 1.20.2 for Docker CLI, Compose and restic, x/net 0.64.0 and
x/text 0.44.0 for all five tools, x/crypto 0.60.0, and for restic the corrected
go-jose 4.1.6, compression and OpenTelemetry dependencies. restic is built without
its optional self-update command and with its upstream `disable_grpc_modules`
tag. Lumen owns release installation; restic does not download replacement code.

restic is the one tool with a source change: `restic/expect-snapshots.patch` tells `prune` which snapshots there are.
`prune` deletes what no listed snapshot uses, so a storage that answers one listing empty or short would cost the data of
every snapshot it left out. The update service keeps the ID of every snapshot it has made or seen; `prune` loads each one
a listing leaves out by its ID and removes nothing where that fails for another reason than the file being gone. The
build of the image tries exactly that.

The Go advisory for the old OpenPGP package is
[GO-2026-5932](https://pkg.go.dev/vuln/GO-2026-5932). The fixed module separates
that deprecated package. None of these four binaries links it.

Verification in the Dockerfile runs the relevant upstream repository, crypto,
Compose, Docker CLI and `kubectl` tests before building. Container scanning still applies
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

Regenerate the tool notices from the four binary reports with:

```sh
python3 scripts/collect_go_notices.py --output licenses/updater-tools \
  --build-info deploy/updater-tools/docker/build-info.txt \
  --build-info deploy/updater-tools/compose/build-info.txt \
  --build-info deploy/updater-tools/rclone/build-info.txt \
  --build-info deploy/updater-tools/restic/build-info.txt
```

For `kubectl`, unpack the source archive named in `deploy/Dockerfile.updater` into an empty folder and add what the
manifest lacks, without downloads. The `golang.org/x` versions raised here are the ones the first command has collected;
the vendored copies of the archive serve only the modules left at the upstream version:

```sh
python3 scripts/collect_go_notices.py --output licenses/updater-tools \
  --build-info deploy/updater-tools/kubectl/build-info.txt --vendor <unpacked archive> \
  --vendor-origin https://codeload.github.com/kubernetes/kubernetes/tar.gz/refs/tags/v1.36.2
```
