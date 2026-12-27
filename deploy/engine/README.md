# OpenCode in the Linux x64 images

An image built from source carries the program (`LUMEN_ENGINE=carried`, the default). The published images do
not (`LUMEN_ENGINE=fetched`, set by [container_release.py](../container_release.py), which refuses a published image
that holds it): the running server loads the same pinned release from its makers, checks size and SHA-256 against
the pin and places it in `code-runtime/engine/<version>/` of its data folder; a new pin needs nothing else for that.

The API and Code builds use the same upstream Linux x64 baseline binary. The
[pin](upstream.json) names the upstream commit, source metadata hashes, archive
size and digest, executable size and digest, and notice inventory digest.
Both Dockerfiles run the same [verification step](build-engine.py). The build
fetches the pinned public release. An image that carries it downloads nothing at engine start.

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

For a version change, in this order:

1. Review the new upstream assets and license sources.
2. Set the version in the shared client in its source repository and copy it
   (`scripts/update_shared_crates.py`).
3. Write the pin, the license inventory, `engine-catalog.json.gz` and the
   [source inventory](../../docs/dependencies.md) anew.
4. With both engine files and no network, continue a waiting run and a Code
   conversation on the new engine and back on the old one. Stored conversations
   keep their format identifier (`CONVERSATION_FORMAT`); it changes only together
   with a translation of them.
5. Compare the tools, plugins, built-in settings and model windows with the old
   engine; what is new and reaches past Lumen's rights or lowers a window goes on
   the plugin list.
6. Compare the executable and receipt inside both built images, and check the
   active local plugin, provider choice, tools, recovery and rollback before use.

Verify the receipt, executable, notices and source inventory for this release.
Only the full rebuild of both images drops the legacy SDK from the shipped files.

The [source offer](../../licenses/SOURCE-OFFER.txt) lists the runtime sources.
Verify availability and relinking for the exact release before distribution.
