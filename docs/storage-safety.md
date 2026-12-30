# Storage safety on a small Lumen Server

Approved scope: explicit additional storage for backups (recommended for vaults); small local
control plane; reserve space before writes; protect stored files with encryption.
No new daemon, queue, Redis, Docker socket or automatically provisioned disk.

## Contract

- Optional external mounts never gate Docker or the control plane. Bind only a
  persistent local parent with host-to-container propagation; keep per-target
  markers and refuse file writes when the external child is absent. Text chats
  remain in PostgreSQL even when their optional report file cannot be written;
  required file/audio/routine outputs still fail. See [mount setup](storage.md).
- Reuse storage targets and Objects. File, Photos, application, vault and backup placements
  are explicit. Photos and vaults start on the target of user files, which may be the
  server's own disk. Local-system targets are not valid new backup destinations. A
  filesystem backup root must be a different filesystem from LUMEN_DATA; S3 is allowed
  after a successful probe.
- Existing database vault ciphertext remains readable/exportable until an admin
  explicitly migrates it. Copy, read back and hash-check each version, then switch
  the reference transactionally. Never remove source bytes before that check.
- New vault versions store only object location, length/hash and CAS metadata in
  PostgreSQL. Permissions, current-head atomicity, idempotence and rekey rules stay.
- A set target budget and the free-space reserve gate writes. Writers sharing a
  filesystem take their room in turn under a PostgreSQL advisory lock, so they cannot reuse
  the same free bytes; where the disk cannot hold the room for a file at once, the turn lasts
  until the file is written. Refuse busy/full destinations rather than buffer unboundedly.
  S3 has only its budget (100 GiB proposed at setup); physical free space is unknown.
- Minimum reserve defaults to a tenth of the disk, at least 2 GiB and at most 10 GiB; admin can adjust. Usage/warning/full
  state is visible with no recursive filesystem scan. Never fallback to local.
- Encryption is opt-in per target, default off (migration 062). When enabled, encrypt
  new object payloads using existing cryptography AES-GCM and HKDF with
  per-object salt and authenticated chunk identity/length. Fixed-size chunks permit
  bounded-memory seek/read for Reader and Restic. No custom cipher. Server-managed
  object encryption is distinct from end-to-end KDBX/Restic encryption. Metadata
  and live PostgreSQL texts remain outside this layer; full disk encryption is a
  deployment concern pending the user's preference.
- Existing plaintext objects remain readable and explicitly identifiable. Migration
  writes a new encrypted object, verifies content, then switches metadata; never
  claim legacy files are already encrypted. Server recovery key must be retained.
- Bounded uploads/downloads; vault upload spool no longer a 64MiB bytearray. S3 uses a bounded 1 MiB range cache. Small
  VM defaults limit parallel transfer work and rotate container logs. No automatic
  removal of user files, previous versions or backups.

## Implementation order

1. Authenticated bounded-memory object codec, target accounting/reserve and tests.
2. External vault references and verified resumable migration; write gates for backups.
3. Guided Vault setup and storage status/limits, DE/EN, then runtime verification.

## Boundaries / checks

Trust boundaries: users and device tokens -> RLS/CAS; storage administrator ->
configured folder or validated S3 origin; NAS/S3 bytes -> authenticated decoder. Tampered/truncated
objects, swapped object IDs, failed mounts, parallel writes, low disk, quota exhaustion,
failed verification, revoked members and interrupted transfers must fail closed.
No personal credentials or vault plaintext in tests/logs. No new dependencies.

Run `python3 -m pytest tests/test_storage.py tests/test_vault_sync.py
 tests/test_vault_shared.py tests/test_storage_safety.py --basetemp /path/on/test-data-filesystem`
in the isolated development environment;
`npm --prefix web run build`; full backend suite and real browser/native tests
before local rollout. Back up DB and immutable runtime images before deployment.


Verified 2026-10-06: 196 backend tests passed, 8 optional environment-dependent
checks skipped. Following the final S3 range-cache/upload-limit and empty legacy
repository repin changes, all 16 affected storage/vault checks passed, including
real restic init/backup/check/restore against filesystem and Moto S3. Web build,
Ruff and browser crypto/PRF checks passed. Real browser: missing-storage gate,
separate-filesystem setup (no policy mocking), KDBX create/edit/export path,
masking, dirty navigation, DE/EN, 320/768/1024/1440 widths and virtual PRF unlock.
Physical Face ID and a real NAS/S3 provider remain outside this local check.


Historical installation on 2026-10-06: API/worker `lumen-server-storage:9afd587`, web
`lumen-server-web-storage:9afd587`. Runtime source hashes matched the immutable
archive. HTTPS certificate verified with local CA; all services healthy. All five
existing file objects migrated through the installed UI and read back with identical
IDs, sizes, hashes and destinations. Old plaintext objects removed after verification.
A checked restic-encrypted pre-change recovery snapshot remains under private
`.runtime/storage-release/`; its key is private and not versioned. The installed
synthetic test account was removed. At that historical deployment no additional Vault target had been configured,
so new Vault writes remained deliberately gated. This does not describe the
current operator configuration. No real-vendor NAS or physical Face ID
claim; native full upload was not rerun against production because it has no
eligible storage. Native API/CAS/revocation contracts passed against disposable
external-storage fixtures. No Git push.


Opt-in correction 062: the destination checkbox defaults to false, including on
upgrade. Existing objects retain their own encoding and remain readable. Retry
reservations keep their original encoding across settings changes. Explicit
"encrypt existing files" remains an independent opt-in action. Native KDBX/Restic
protection and encrypted storage credentials are unchanged.

Installed opt-in correction: API/worker `lumen-server-optin:6519a0e`, web
`lumen-server-web-optin:6519a0e`. All targets default off, five existing encrypted
files read back with unchanged checksums. Real installed DE/EN checkbox toggled
on/off and left off. 195 backend tests passed, 10 optional checks skipped; 17
affected storage/vault/context checks passed, 2 optional S3 cases skipped. Build,
Ruff and installed source hashes verified; private encrypted DB snapshot retained.
Temporary browser account removed. No push.
