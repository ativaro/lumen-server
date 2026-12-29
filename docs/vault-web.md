# Browser Vault implementation contract

Current client: personal and shared browser vaults with conflict-safe encrypted
version transport, passkey/PRF unlock and optional mobile-assisted unlock. Desktop
uses the same server app in a device-bound host. There is no separate weak Lumen PIN.
Existing encrypted KDBX transport remains compatible.

## Boundaries and acceptance

- Decrypt/edit/encrypt KDBX in the trusted client. Master passwords, vault keys and
  PRF outputs are not sent to the server. Published assistant metadata is a separate
  exception: entry ID, title, kind and service origin may be stored in the account
  catalogue. “Für Lumen nicht freigeben” hides an entry from that catalogue.
- An explicit use request can give the dedicated connector one credential for
  the approved action; this does not send the secret to the language model or
  unlock the whole vault on the server. MCP session delegation has its own
  time-limited contract: [delegated MCP sessions](vault-mcp-sessions.md).
- Personal versions reuse the existing CAS protocol and account RLS.
- Shared vaults have explicit members, read/edit roles and an owner. They use a
  separate shared passphrase, communicated outside Lumen. Removing a member requires
  re-encryption and a new passphrase, atomically with revocation. Old downloaded
  ciphertext/known secrets cannot be recalled. Remaining members need the new passphrase.
- Browser sharing does not silently grant a model, server worker or desktop access.
- Merge authenticated KDBX of the same origin; preserve histories and conflicting
  entry states. CAS recheck; bounded retries, never overwrite an unseen version.
- Device unlock uses WebAuthn PRF + HKDF + AES-GCM to protect KDBX credentials.
  Require user verification. System PIN, Face ID, fingerprint or security key are
  selected by the OS. Unsupported PRF => master-password fallback, never a stored
  plaintext secret or low-entropy PIN wrapping key. Local wrappers are scoped to
  account, origin and vault; remove explicitly. Password recovery remains essential.
- Lock on navigation, page hide, and five-minute inactivity. No plaintext cache.
  JavaScript cannot guarantee zeroization of strings or defend against compromised
  same-origin scripts/browser extensions. HTTPS and trusted server code are required.

## Historical implementation sequence (06.10.2026)

1. Account-authenticated opaque personal transport + isolation/CSRF tests.
2. KDBX crypto interoperability, bounded KDF, merge/conflict preservation tests.
3. Browser UI: unlock/create, search/filter, add/edit/trash, reveal/copy, encrypted
   export, lock, merge and passkey device enrollment/removal.
4. Explicit shared vault membership + atomic rekey/removal and authorization tests.
5. Browser human-path tests with synthetic records, responsive checks, dependency
   audit/licenses, full backend tests and web build, runtime rollout with rollback.

Current test entry points: `python3 -m pytest tests/test_vault_sync.py
tests/test_vault_shared.py tests/test_vault_catalogue.py`,
`npm --prefix web run test:vault` and `npm --prefix web run build`.
Use the isolated development environment, never a personal vault as a fixture.
Backend: the native Vault routes (`rust/src/vault_sync.rs`) with PostgreSQL transactions and RLS. Frontend uses React,
project CSS tokens and tr() translations; KDBX library and WebCrypto, no bespoke
cipher. Tests use synthetic credentials only. Never open the user's real vault.

## Using Lumen Vault

Open **Vault** in Lumen Server. **Sicherungen** is a separate main-menu entry,
not a tab in the password vault.
For an existing local vault, an explicitly reviewed encrypted import/synchronization
is required; opening the current desktop app alone does not import a legacy vault.
Unlock the personal browser vault with its master passphrase (and key file, if used). Creating a separate personal vault on both endpoints produces different
vault identities and intentionally cannot be silently merged.

After unlocking, use **Geräteentsperrung einrichten**. The browser asks your OS for
a passkey with user verification. Depending on its authenticator, this is Face ID,
fingerprint, Windows Hello or the **device PIN**, not a separate weak Lumen PIN.
The authenticator must support WebAuthn PRF. Otherwise keep using the master
passphrase. The server account must already be signed in: this unlocks the vault,
not the server account. Each browser must enroll its local encrypted wrapper; a
synced passkey alone does not copy the wrapper. Keep the master passphrase for
recovery. Removing the link deletes the local wrapper, not the OS passkey.

**Gemeinsamer Tresor** creates an independent shared KDBX. The owner invites exact
existing Lumen account emails as readers or editors. The shared passphrase travels
through a separate secure channel. Revocation requires a different passphrase and
re-encrypts the current vault atomically with membership removal. Remaining members
need the new passphrase and must re-enroll device unlock. Old downloaded copies or
known passwords cannot be recalled; change affected service passwords separately
when that is necessary. Shared vaults currently work in the browser, not native
shared desktop synchronization. They do not grant the assistant access to secrets.

**Abgleichen** refreshes versions. Writes merge the current remote head before
publishing and use compare-and-swap. Non-overlapping entry changes merge automatically;
concurrent changes to the same entry remain explicit conflict copies. A reader
refreshes without publishing. The server cannot decrypt or merge a locked vault.
The existing opaque desktop background transport remains available while locked.
Unsaved browser form drafts are not encrypted snapshots: save before leaving the
page. Locking, hiding the page, leaving it or five-minute inactivity clears worker
state. Clipboard lifetime is managed by the browser/OS; no automatic clearing is
promised. Exported files are encrypted KDBX.

## Compatibility and dependency boundaries

Browser editing supports KDBX4 with bounded Argon2d/Argon2id and ChaCha20 protected
fields, including files from the installed Lumen native broker. kdbxweb 2.1.1's
legacy Salsa20 source has no explicit upstream grant, so the build removes that
module and rejects legacy Salsa20 files. A hash-checked build patch also corrects
its KDBX end-of-header marker. Native files omitting optional numeric metadata are
normalized before save for native/KeePassXC compatibility. The patch fails closed
on unknown package bytes. See THIRD_PARTY_NOTICES.md and licenses/web.
No new GPL/AGPL dependency is used by this feature. Dependency notices and SBOM
cover the shipped code; this is not an independent legal certification.

The vault version store holds KDBX ciphertext. Shared vault titles/member names
and explicitly published assistant entry labels/origins are visible to the server;
therefore the entire vault feature is not metadata-blind. The browser is part of the trusted computing
base. HTTPS, CSP and account isolation do not protect against a malicious server
shipping modified JavaScript, browser extensions or an already compromised device.
This feature has not received an independent cryptographic/security audit.

References: [WebAuthn PRF](https://www.w3.org/TR/webauthn-3/#prf-extension),
[kdbxweb](https://github.com/keeweb/kdbxweb), [hash-wasm](https://github.com/Daninet/hash-wasm).

## Historical verification and rollout (06.10.2026)

- Full backend suite: 188 passed, 10 optional checks skipped. New tests cover browser
  account/CSRF isolation, reader/editor/owner permissions, revocation, old epochs,
  CAS branches, idempotent rotation and device revocation during streamed upload.
- `npm --prefix web run test:vault`: encrypted roundtrip, wrong-password rejection,
  masked detail retrieval, concurrent/deleted-entry conflicts, different-vault
  rejection, header compatibility, credential-based reopening, key rotation and
  authenticated passkey wrapper/account/origin/vault separation.
- Real Chromium + backend: create/edit/lock/unlock, mask/reveal/cancel, readonly
  Enter behavior, shared membership/revocation with a deliberately lost successful
  response, WebAuthn PRF using a virtual authenticator. Physical Face ID was not
  tested. Master-passphrase fallback remains available.
- Responsive checks at 320/768/1024/1440 px; native broker and KeePassXC reopen a
  browser-edited synthetic KDBX; the installed broker also opens a browser-created vault. Build/typecheck and dependency audits pass.
- Build reports existing main-chunk size advice and the library's unused Node
  crypto import being externalized. Actual browser crypto/worker paths are tested.

Before local rollout, retain private DB dump and previous immutable image IDs.
Migration 060 is additive. Rollback replaces API/worker/web images and leaves the
new encrypted tables intact; never drop them as part of an application rollback.
Database backups include both personal and shared encrypted versions. Tests never
open or modify the user's vault.

Repeatable real-browser check: sign in a disposable account named
`vault-browser-check@test.invalid` on a loopback test instance, then run
`LUMEN_PLAYWRIGHT_CLI=/path/to/playwright_cli.sh LUMEN_BROWSER_TEST_URL=http://localhost:18670 node scripts/check_vault_browser.cjs`.
It refuses other accounts and covers local crypto, dirty navigation, masked fields,
responsive widths, DE/EN, virtual PRF enrollment/unlock/removal and tab locking.
The server must use only disposable test data for this check.

### Installed verification (06.10.2026)

Local API/worker run `lumen-server-vault:a0bdbae`; web runs
`lumen-server-web-vault:a0bdbae`, built from the immutable Git archive.
The same browser check passed against https://localhost:18443 with a disposable
account, including PRF enrollment/unlock/removal. Unsupported PRF fails closed.
Installed source hashes, served JavaScript bytes, CSP, trusted-CA HTTPS and the
worker heartbeat were verified. The test account and its encrypted versions were
removed afterward. Private rollback descriptors, DB dump and runtime evidence are
kept under `.runtime/vault-release/` (not tracked).


Storage update 061: new vault ciphertext goes to the storage assigned to vaults (since update 478 the
normal storage unless another target was chosen); old database ciphertext remains readable until verified migration. Additional encryption of ordinary file objects is opt-in per storage target;
encrypted objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and the stored objects. The
[server backup](server-recovery.md) includes those of external targets only for a destination that has
**Include files from storage locations** switched on; otherwise back up that bucket or folder yourself.
Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
