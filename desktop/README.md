The two connector modules here are generated artifacts of **Lumen Desktop**, not independently maintained source.

After a reviewed Desktop transport change, run `python3 scripts/update_desktop_connector.py /path/to/lumen-desktop` and commit the generated modules and `connector.json` together. The helper copies committed Git objects and refuses uncommitted module changes. The manifest records the exact source revision and SHA-256 hashes.

`python3 scripts/update_desktop_connector.py` and `tests/test_desktop_connector_artifact.py` check the pin. The installer validates and snapshots both modules before writing program files. Runtime operation never fetches source code. Native helpers still come from the existing Desktop installation, as required by this SDK's installer.
