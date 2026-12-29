# Lumen Server · installation and operation

## New container installation

Build it yourself: `./lumen install --build` (see [README](../README.md#build-from-source)).
Without building: the [installation command](../README.md#install-with-one-command) downloads a fixed, verified package to
`/srv/lumen` and leads into the web setup. The package does not build any sources on the target host.

The start script `lumen` supports `status`, `logs`, `stop`, `start`, `link`, `certificate` and `check`. For a
self-built installation with default paths, for example:

```sh
~/.local/share/lumen-server/lumen status
~/.local/share/lumen-server/lumen logs
```

[Addresses, certificates and container operation](container/README.md) explain
local HTTPS, existing reverse proxies and optional storage targets.

The separate **Rust updater** manages signed private versions (images and settings),
encrypted backups and the way back after failed updates.
[Setup, maintenance window and security limits](../docs/server-updates.md).
Device backups in the **Backups** menu remain separate from this and do not replace a
backup of the server data and keys. The source archive updater and its
separate host web interface have been removed.

## Development and existing source installations

The following steps apply to the cloned source project with its `.env`
and `compose.yaml`. `./install-source.sh` creates `.env` with mode 0600 and builds
and starts the Compose services. Existing keys and data are not replaced.

The default is HTTPS on `127.0.0.1:18443`. The database and the Restic service have no
published host port; the API entry point is reachable only through Caddy.
For a VM, pass `--origin https://HOST:PORT --bind IP`. Without `--email`,
Caddy creates a local CA. Trust only its **public** root certificate on clients.
Lumen Desktop (1.2.0-280 or newer) receives it with its connection link; the
command-line connector takes it with `--ca-file`. Never distribute `root.key`.
For a public domain, use `--email` for ACME; DNS and port 443 must
fit. A reverse proxy needs the same canonical `LUMEN_ORIGIN` and must not
publish a second, unprotected API entry point.

## Setup

1. Open the web address, use the setup key from `.env` and create the first account.
2. Set up a second factor in Settings; keep the recovery codes separately.
3. Set the AI provider and model. The model ID has the form `provider/model`. OpenCode is pinned to one release and checked with SHA-256: an image you build yourself contains it, with the published images Lumen [downloads it itself](container/README.md#opencode).
4. Invite further users. Personal content stays bound to the account; materials are shared in a targeted way through projects and their access rights.
5. Pair devices and carry out a backup/restore trial with test data.

For Ollama Cloud: provider ID `ollama-cloud`, a matching model ID `ollama-cloud/MODEL`, base URL `https://ollama.com/v1` and your own API key. The administration has to approve further compatible API origins explicitly: with `LUMEN_PROVIDER_ORIGINS` (comma-separated plain origins, `https://…`, for a local model in your own network also `http://10.0.0.5:11434`) or in the server administration under Settings → AI and models, directly where an address is refused; under Advanced there it can be approved for others. An `http://` address is approved in the interface only after an explicit notice about the missing encryption; loopback, link-local and multicast addresses stay blocked. Do not approve local metadata or admin addresses.

## Update management

The administrator operates updates under **Settings → Administration → Server updates**.
The background service stays active when the app restarts.
[Host commands and one-time setup](../docs/host-console.md).

## Backing up and restoring a source installation

Compose volumes:

- `db-data`: users, encrypted provider configuration, notes, tasks, queue and routines.
- `app-data`: uploads and separate engine profiles.
- `service-keys`: keys for encrypted delegated service connections; without them these connections cannot be decrypted after a restore.
- `backups`: Restic repositories that are already encrypted on the client.
- `caddy-data` / `caddy-config`: TLS data, including a private local CA where there is one.
- `.env`: server keys. Without the original `LUMEN_SECRET_KEY`, saved provider configurations stay unreadable.

All these parts belong in the **separately encrypted administrator backup** (`code-runtime/engine/` in the app volume holds only the downloaded OpenCode and can be left out). For a consistent export, stop all writers (`web`, `worker`, `api`, `rest`) during the maintenance window; PostgreSQL stays available for `pg_dump -U lumen -d lumen -Fc`. Then back up the volumes and `.env` and start the previously running services again. Do not copy the active PostgreSQL data directory. Data in external storage targets additionally belongs in their own verified backup; an export of the local Compose volumes does not include it automatically. Test a restore on a separate test instance first; never upload `.env` or the private CA key to tickets or Git.

Normal device access may create and read append-only backups, but not remove existing blocks/snapshots. Retention requires a separate administrative maintenance path with a check; do not simply switch off append-only. The default limit per device repository is 100 GiB (`LUMEN_BACKUP_QUOTA_BYTES`). Check host storage and `docker compose ps` regularly.

## Narrowing down errors

The Compose commands in this section apply to the source code path. With the
container package, first use the installed starter with `status` or `logs`.

- API/worker do not start after a boot because an external bind path is missing: replace direct disk bindings with a permanently local root with optional sub-mounts; see [storage setup](../docs/storage.md#disk-smb-or-nfs). Do not make Docker depend on the external target. This way chat and settings stay available; only access to the missing storage target fails.
- The browser reports `ERR_CERT_AUTHORITY_INVALID` for the local server: `python3 deploy/trust_local.py` imports its public CA into the Chromium NSS store of the current user; reload the page and restart the browser if necessary. Do not switch off certificate checks. The script takes the old and the new NSS path into account, following the [Chromium documentation](https://chromium.googlesource.com/chromium/src.git/+/refs/heads/main/docs/linux/cert_management.md). For Firefox, import the exported public CA certificate through its certificate manager.
- The UI shows server errors: match the reference ID with `docker compose logs api`. The logs contain the error type and ID, no request bodies or keys.
- Task service not ready: `docker compose ps` and `docker compose logs --tail 80 worker`. Tasks stay in PostgreSQL. After an execution that was aborted in an unclear way, there is no blind repetition.
- The model returns HTTP 401/403: check your own credentials, the provider approval and availability. An entry in the model catalogue does not yet prove successful inference.
- A backup fails: check free space/quota, device revocation and CA trust. `restic check --read-data` and a restore trial give stronger evidence than an upload success report.

## Task limits

`LUMEN_USER_PENDING_TASKS` limits open interactive tasks per executing
account to 20 by default. A task that waits for the person (her permission or
her computer) takes no place; one that is queued, running or about to pause
does. Independently of that,
`LUMEN_TASK_SCOPE_PENDING_TASKS` limits tasks in the existing internal data and
rights scope (`tasks.data_owner`) across all executing accounts to 100 by default.
Counting, assignments and access rights stay unchanged.
`LUMEN_USER_TASKS_PER_HOUR` continues to limit newly created interactive tasks per account
to 100 per hour by default. Automatic Photos tasks do not count
towards these interactive budgets.

`LUMEN_PHOTO_PREVIEWS=false` pauses the automatic scheduling of previews and
local person/subject analysis together. Tasks that are already scheduled may
run out; before a backup or migration the existing idle and
drain checks are also required. The background lane stays limited to two open tasks,
one per executing account and one executing worker. Failed
analyses are attempted automatically at most three times, with gaps of one
and two minutes; a manual new attempt resets this error budget.
Manual pauses and cancellations are not lifted automatically. An activated
library can switch off `auto_analysis`; old settings clients without this
field keep an opt-out that has already been set.

## Development environment and tests

Use Python 3.14 and Node 24. Tests need PostgreSQL. A separate local development instance runs via `compose.dev.yaml` on 127.0.0.1:18672. Values for `LUMEN_DB_PASSWORD`, `LUMEN_SETUP_TOKEN`, `LUMEN_SECRET_KEY` belong in `.runtime/dev.env` (0600), not in Git.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
docker compose --env-file .runtime/dev.env -f compose.dev.yaml up -d
.venv/bin/python scripts/manage.py serve
# another terminal:
.venv/bin/python scripts/manage.py worker
npm --prefix web ci
npm --prefix web run dev
```

For `pytest`, create a separate database `lumen_test` in the development PostgreSQL. `tests/conftest.py` uses only this database. Browser tests use a synthetic account. `scripts/check_stack.py` is deliberately meant only for a **fresh local** Compose test installation and refuses an instance that is already set up. `scripts/check_bridge.py` adds the real MCP/Restic test; its credentials are kept only in `.runtime/`.

Updates: [verified update path](../docs/updates.md) with an encrypted backup, new volumes, migration/health check and a permanent switch-over point. Before a new installation is approved, an automatic fallback is possible; after new writes, it never blindly switches back to older data.
