# Browser Vault implementation contract

Requested: browser password manager, shared vaults, conflict-safe synchronization,
PIN/passkey/Face ID unlock. Existing personal KDBX transport remains compatible.

## Explicit assistant catalogue and one-use consent (2026-10-13)

The user explicitly extended the original boundary below for Desktop and Server.
After local unlock and opt-in, the browser publishes only entry ID, title, type and
HTTPS origin. This account-scoped catalogue remains visible to Lumen while locked;
no username, URL path/query, private notes or protected fields are published.
These selected labels are intentionally stored outside the KDBX and may reach the
configured model. Removing the catalogue cancels pending requests; labels already
included in conversations cannot be recalled.

For token entries, the assistant can propose one fixed HTTPS API operation. Only
the authenticated browser approval button may obtain the selected credential
fields from the crypto worker and send them transiently to the server connector.
The master password and complete vault remain in the browser. The connector uses
the fields once for the approved origin/method/path/body; no approval/export tool
is exposed to the model, and generic auto-approve cannot bypass the button.
Version changes, lost membership, expiry, decline and replay fail closed. Existing
administrator-approved service origins and hardened HTTPS transport are reused.
Known credential reflections are rejected before storing or returning a result;
arbitrary adversarial service encodings are not guaranteed detectable.

This scoped exception replaces the older absolute statement below that no titles
or plaintext fields ever cross the browser API. Secret plaintext never becomes
model input intentionally; credential fields cross only for the exact approved
connector action. Other entry types remain discoverable but are not supported by
the server execution connector. Unlock/catalogue visibility grants no secret use.
Pending requests now open the existing browser unlock form in a modal above the
current page, including chat, when the matching vault is locked. Polling is
restricted to visible, authenticated pages; the browser is not launched remotely.
Password/passkey unlock and the exact operation approval remain separate. Closing
the modal terminates its crypto worker. Dismissed requests are not prompted again
within the same page session; a new request may prompt again. The normal Vault
page's unlocked scope suppresses redundant password prompts. No master password
is sent to the server or the model.
Migration 100 adds owner-isolated catalogues and single-use requests, not secret
storage. Rollback retains the additive tables. Installed on Staging, not promoted
to production. Evidence and remaining limits: `../../tasks/vault-assistant-access.md`.

## Boundaries and acceptance

- Decrypt/edit/encrypt KDBX in the browser only. No plaintext, master passwords,
  passkey PRF outputs, entry titles, or search terms in API calls, logs or model context.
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

## Build order and verification

1. Account-authenticated opaque personal transport + isolation/CSRF tests.
2. KDBX crypto interoperability, bounded KDF, merge/conflict preservation tests.
3. Browser UI: unlock/create, search/filter, add/edit/trash, reveal/copy, encrypted
   export, lock, merge and passkey device enrollment/removal.
4. Explicit shared vault membership + atomic rekey/removal and authorization tests.
5. Browser human-path tests with synthetic records, responsive checks, dependency
   audit/licenses, full backend tests and web build, runtime rollout with rollback.

Commands: `.venv/bin/python .runtime/run-tools-tests.py tests/test_vault_sync.py`
(add new vault tests); `cd web && npm run build`; `npm audit --omit=dev`.
Backend follows existing FastAPI/psycopg transactions and RLS. Frontend uses React,
project CSS tokens and tr() translations; KDBX library and WebCrypto, no bespoke
cipher. Tests use synthetic credentials only. Never open the user's real vault.

## Using Lumen Vault

Open **Vault → Tresor** in Lumen Server. **Sicherungen** remains the adjacent tab.
For an existing desktop vault, first enable its encrypted server synchronization;
then unlock the personal browser vault with its master passphrase (and key file,
if used). Creating a separate personal vault on both endpoints produces different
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

The server stores only KDBX ciphertext and metadata (shared vault titles/member
names are visible to the server). The browser is part of the trusted computing
base. HTTPS, CSP and account isolation do not protect against a malicious server
shipping modified JavaScript, browser extensions or an already compromised device.
This feature has not received an independent cryptographic/security audit.

References: [WebAuthn PRF](https://www.w3.org/TR/webauthn-3/#prf-extension),
[kdbxweb](https://github.com/keeweb/kdbxweb), [hash-wasm](https://github.com/Daninet/hash-wasm).

## Verification and rollout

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


Storage update 061: new vault ciphertext requires explicitly configured additional
storage; old database ciphertext remains readable until verified migration. Normal
file objects are encrypted with the server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and all external targets; external targets are
not copied by the existing server recovery bundle. Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
