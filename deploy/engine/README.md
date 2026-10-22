Copy `build-engine.py`, `opencode-sdk132-stockpatch.diff` and
`models.dev-api.json.gz` together into the builder. Python3.12+, git and a
Linux-x64 build host are required. No personal environment is inherited.

```sh
python build-engine.py --work /build/engine-work --output /build/engine-output
```

Both paths must be new directories; their parents must exist. Put the build on
a volume with at least4GiB free. The recipe fetches verified public source/Bun
archives, installs only the selected workspace with a frozen lock and disabled
scripts, and invokes the unchanged upstream build script for Linux x64 only.
The CLI/server binary omits the embedded standalone OpenCode Web UI.

Output contains `opencode`, source inputs, MIT licenses and `receipt.json` with
measured binary/source/security hashes. The pinned public models.dev snapshot
is bundled as a618KB input to keep build metadata stable. No provider
configuration, model invocation, service call, installation or deployment occurs.

The patch changes the SDK pin and corresponding lock/patch registration. All
stock OpenCode SDK patch additions/removals are retained; only their surrounding
SDK1.32 context changes. SDK1.32's cross-origin redirect and issuer-binding
security changes remain. The original unused SDK1.29 patch file remains in the
upstream source archive; the registered patch targets1.32.

Local qualification is recorded in the sibling `qualified-engine.json`: actual
native redirect rejection and paginated discovery after session404 recovery,
plus offline pagination-cache/scope checks. These are bounded checks, not the
entire upstream test suite. The build recipe itself records source/security
verification and does not claim to have repeated those behavioral probes.

Identical verified inputs in two different absolute build directories produced
different binary bytes. The recipe records each measured output hash and does
not claim bit-for-bit reproducibility across builder directories. Only Linux x64
has been built and qualified; no other architecture is covered.
