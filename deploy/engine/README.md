# OpenCode in the Linux x64 images

The API and Code builds use the same upstream Linux x64 baseline binary. The
[pin](upstream.json) names the upstream commit, source metadata hashes, archive
size and digest, executable size and digest, and notice inventory digest.
Both Dockerfiles run the same [verification step](build-engine.py). The build
fetches the pinned public release. No downloads are needed at engine start.

Run the step from the repository root using an existing archive and new paths
for the work and output directories. Use Python 3.12 or newer on Linux x64.

```sh
python3 deploy/engine/build-engine.py \
  --work "$BUILD/work" --output "$BUILD/engine-output" \
  --notices licenses/opencode --archive "$ARCHIVE"
```

With `--archive` the tool never falls back to a download. It accepts one regular
file named `opencode`, checks its bytes before execution and verifies the exact
version string. The result contains the binary, notices for OpenCode and the MCP
SDK listed by the lock, and a receipt. The complete dependency notices are
packaged under `/app/licenses/opencode/`. The model metadata used for Lumen's
address lookup is a separate build input. It is not the engine's embedded catalog.

`engine-catalog.json.gz` is that embedded catalog, one provider at a time, in the
format the engine reads through `OPENCODE_MODELS_PATH`: a run's engine builds its
own provider only, which saves about 0.1 s per start. [catalog.py](catalog.py)
reads it out of the pinned binary and keeps a provider only if an engine given
its entry reports exactly what an engine with the embedded catalog reports.
Every other provider keeps the embedded catalog. Make the file again after every
engine change; a test fails while it belongs to another binary. Without network:

```sh
unshare -rn sh -c 'ip link set lo up && python3 deploy/engine/catalog.py --binary "$BUILD/engine-output/opencode"'
```

For a version change, review the new upstream assets and license sources, refresh
the metadata, `engine-catalog.json.gz` and inventory, and update the shared client's version through its
source repository. Rebuild the [source inventory](../../docs/dependencies.md),
then compare the executable and receipt inside both built images. Check the
active local plugin, provider choice, tools, recovery and rollback before use.
Verify the receipt, executable, notices and source inventory for this release.
Only the full rebuild of both images drops the legacy SDK from the shipped files.

The [source offer](../../licenses/SOURCE-OFFER.txt) lists the runtime sources.
Verify availability and relinking for the exact release before distribution.
