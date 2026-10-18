# Lumen Vault: isolated qualification entry points

These are required additional release checks for the Vault qualification profile.
They do not replace the ordinary test suite. Run from this repository with the
existing server test virtualenv; Linux, bubblewrap and PostgreSQL tools are needed.
The runner creates and removes its own PostgreSQL cluster, masks operator runtime
configuration and has no host network or personal home access.

```sh
/path/to/server/.venv/bin/python -B scripts/check_vault_isolated.py
```

The default includes `tests/qualify_vault_environment.py` and the existing Sync,
Shared Vault and catalogue tests. The environment qualification asserts the
private namespaces, controlled marker detection and resource limits. These
assertions require this runner, rather than an arbitrary developer database.

The real encrypted restore drill is also mandatory before release of backup and
restore changes. Supply existing, reviewed tools and web dependencies read-only:

```sh
/path/to/server/.venv/bin/python -B scripts/check_vault_isolated.py \
  --node /path/to/node \
  --restic /path/to/restic \
  --web-dependencies /path/to/web/node_modules \
  tests/qualify_vault_environment.py tests/qualify_vault_restore.py
```

The restore test pins the Restic binary hash and uses real encrypted KDBX data,
Restic and PostgreSQL dump/restore in a second empty owned cluster. Its scope is
local filesystem storage and synthetic clients; it does not qualify Talos, S3,
hardware, TLS or device keychains. A different Restic binary needs an explicit
reviewed provenance update, not a skipped assertion.

`qualify_vault_*.py` are explicit qualification tests. They are deliberately not
collected by plain `pytest tests`: their environment invariants and own-cluster
restore must not execute against an operator's database. Their assertions remain
intact. A release must record both commands, their source/tool hashes and results;
ordinary pytest collection alone is not a qualification receipt.

Additional pytest options can be passed after `--`, for example:

```sh
/path/to/server/.venv/bin/python -B scripts/check_vault_isolated.py -- tests/qualify_vault_environment.py --collect-only -q
```

This explicitly selects the environment qualification and forwards pytest options
without treating them as runner options. Supplying any test arguments replaces
the default selection; it does not append options to the defaults.
Missing dependencies or unrelated failures in ordinary collection must be reported;
they must not be suppressed to obtain a green qualification result.

Shared-vault, membership and epoch changes additionally require the genuine
KDBX rekey/history drill with fresh API clients and Node sessions:

```sh
/path/to/server/.venv/bin/python -B scripts/check_vault_isolated.py \
  --node /path/to/node \
  --web-dependencies /path/to/web/node_modules \
  tests/qualify_vault_environment.py tests/qualify_vault_shared_rekey.py
```

This checks real encrypted versions, old/new keys, member revocation, stale CAS
branches and preserved entry history. It does not imply browser UI, concurrent
transaction, hardware or retroactive erasure of previously downloaded copies.
The browser entry lifecycle regression in
`web/tests/vault-entry-lifecycle.browser.js` runs after the recorded isolated
Q09 A/B fixture has opened the synthetic B entry. It observes clipboard API
invocation with a test double; it never reads or modifies the operator clipboard.
The qualification receipt must retain the fixture, worker instrumentation,
build/source hashes and browser run so this precondition remains reproducible.
