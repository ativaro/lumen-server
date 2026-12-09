# Pinned OpenCode engine build

This is a developer build recipe, not the server installation entry point.
For a server installation run `./lumen install --build` from the repository root. The [private container installer](../../docs/private-install.md) needs a private package offer that is not public yet.

Copy `build-engine.py`, `opencode-sdk132-stockpatch.diff`, `opencode-permission-metadata.diff` and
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

`lumen-backend` compiles the same snapshot in. The engine of a run reads only its
provider's entry from it (`OPENCODE_MODELS_PATH`, `engine_process::models`), which
saves it building every provider before the first answer; it does not refresh the
list then, so prices and limits are those of the snapshot. A model or a provider the
snapshot does not know, and every engine of the settings views, keep the engine's own
list and its refresh. Renewing the snapshot renews both.

The SDK patch changes the SDK pin and corresponding lock/patch registration. All
stock OpenCode SDK patch additions/removals are retained; only their surrounding
SDK1.32 context changes. SDK1.32's cross-origin redirect and issuer-binding
security changes remain. The original unused SDK1.29 patch file remains in the
upstream source archive; the registered patch targets1.32.

The separate permission patch drops only undefined top-level metadata values
before publishing pending requests, in both the v1 and v2 permission services.
Defined values, allow/ask/deny decisions and approval lifetimes are unchanged.
The recipe runs both permission test files before building; their hashes and
the patch hash are recorded with the output. This prevents omitted optional
grep/glob arguments from breaking permission-list responses.

The API image also builds `../engine-sdk/package-lock.json` with the pinned Node
image and `npm ci --ignore-scripts`. The OpenCode plugin SDK1.18.34 tree is read-only
under `/usr/local/lib/lumen-engine-sdk`. Each private engine profile receives the
two package manifests and a link to that tree. The unmodified continuity plugin
therefore loads without an npm installation during task startup. Missing or
invalid packaged dependencies reject startup. Existing generated dependency
caches are replaced; other profile configuration and authentication remain.
The project runtime's conversation profiles receive the same files from the same
function (`engine_process::sdk`) before every engine start; the profile outlives
its engines, so a link found in it is replaced, never followed.

Historical qualification included native redirect rejection, paginated discovery
after session404 recovery, and offline pagination-cache/scope checks. The
per-run evidence belongs to the qualified release; there is no
`qualified-engine.json` included in this directory. A new recipe run records
source/security hashes and does not by itself repeat those behavioral probes
or the entire upstream suite.

Identical verified inputs in two different absolute build directories produced
different binary bytes. The recipe records each measured output hash and does
not claim bit-for-bit reproducibility across builder directories. Only Linux x64
has been built and qualified; no other architecture is covered.
