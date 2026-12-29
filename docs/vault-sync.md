# Encrypted vault transport and earlier native clients

**Current way of operating:** Lumen Vault opens the same device-bound server app
in the browser and on the current desktop. Decryption and editing take place in
the trusted client; the server transport stores encrypted KDBX versions with a
version check. [Vault in the browser](vault-web.md) describes today's entry
point, [mobile approval](vault-mobile-unlock.md) the additional iPhone way.
Device backups have [a menu item of their own](backups.md).

The native Rust/Qt vault and its dialogs described below are an older separate
development and compatibility path. They are neither a precondition nor an
additional offline mode of the current desktop app. Existing encrypted vaults and
takeover copies are kept; this documentation authorizes no automatic migration or
deletion. Through version sync, the server still receives no master key.

## Historical native sync contract of 2026-10-06

One personal KDBX vault per server account, several explicitly authorized
devices. The new capability `vault_sync` is off by default and independent of
Restic backups. In the native Vault, encrypted versions are published or taken
over deliberately. No automatic activation or transmission of personal data at
installation.

Server: exclusively KDBX ciphertext, SHA256, random version identifier,
predecessor identifier and time; no master password, no entry metadata and no
decrypting engine. Transactional writing with expected head and idempotent upload
identifier. On a conflict, the competing version is kept but not made the current
state. User separation through RLS and fresh device authorization. At most 64 MiB
per version, 200 versions and 512 MiB per account; no automatic deletion of
earlier versions.

Desktop: Python only transports files that are already encrypted. The existing
native Rust broker checks hash, format limits, KDBX authentication and key before
a version is taken over locally. The previous local state is kept as an encrypted
backup. On a new desktop, decryption with the original master password happens
exclusively natively. Taken over API/MCP permissions are disabled and have to be
renewed locally. A server admin can delete the service or ciphertext or offer old
versions; this gives him no decryption rights. SHA256 alone proves no
authenticity; the KDBX check in the broker is decisive. A device restored for the
first time has no independent proof of being up to date.

The interface shows the current state and earlier versions, demands a specific
confirmation when replacing and keeps conflict versions. In this step, a
complete version can be chosen or **Merge entries** can be used natively.
Encrypted background transport is available as opt-in; shared native vaults and
key rotation still need a key contract of their own. The existing prerelease and
audit limits of the native Vault are not lifted by this. No new crypto libraries.

Acceptance: two synthetic native profiles, initial takeover, competing
publication, lost confirmation, aborted upload, tampered file, wrong key, another
person's account, revocation, version restore and no plaintext secrets in
transport, logs or temporary files.

## Operation

1. Pair the desktop. On the server, under **Devices → Manage capabilities**,
   explicitly allow **Encrypted vault synchronization**.
2. In the unlocked native **Lumen Vault → Settings → Server sync…**, check server
   and account. **More options → Publish local version** creates an encrypted
   server version. Merely opening the dialog transfers nothing yet.
3. On a new desktop, choose **Take over vault from Lumen Server…** in the empty
   vault view. Select a version and enter the original master password locally.
   With an existing vault, unlock it locally first.
4. **Take over version** checks and deliberately replaces the whole active vault.
   Displaced files stay under `sync-before-<SHA256>.kdbx` in the private local
   vault folder; downloaded versions under `sync-incoming-<UUID>.kdbx`.
   These are still encrypted and need the original password.
   Earlier versions can be imported into an empty native profile.
5. **Remove earlier version…** deletes only the specifically selected,
   non-current server version after confirmation. Local copies and Restic backups
   remain.

No silent retries after network errors: first **Refresh** and check the server
state. Interrupted takeovers change no unchecked active files; on errors after
atomic file replacement, as before, the commit counts as unclear and Vault is
locked. Local copies are not cleaned up automatically.
The existing backup wizard still protects active `vault.kdbx` and
`previous.kdbx`; the additional sync copies are no guaranteed Restic states.

Checked with the native Vault contracts (`tests/test_rust_vault*.py`) and native
Rust/Qt checks. The former live script against the Python server has been removed
since R26.

As of 2026-10-06: 9 server checks including rights and pairing regressions,
6 native Python checks including backup source protection, 25 Rust checks
including parser, reference and process tests and both Qt check programs (27
cases) passed. Clippy, license inventory and a separate RustSec run green;
dependencies unchanged. The dialog was checked rendered with synthetic version
data.
The installed live test checks the original takeover, two offline versions,
upload repetition, keeping conflicts, returning to an earlier version and
revocation.

Migration 041 is additive. Removal after exporting or keeping the required
ciphertexts: disable routers and clients, then `DROP TABLE vault_versions`.
Existing Restic repos and local vaults are independent of this.

## Local merging · 2026-10-06

**Vault → Settings → Server sync → Merge entries** works in the existing native
broker. The server contract stays unchanged: only encrypted KDBX versions, no
entry data. New IDs are added; differing existing IDs stay local and get a remote
copy with `· Sync conflict` in the entry list; the original title stays stored.
User-defined fields and history remain included. Repeating after unlocking again
creates no identical copies.
Omissions delete nothing; locally deleted IDs are found again as new conflict
copies. API/MCP availability is completely disabled.

Deliberately conservative: no decision by timestamp or automatic resolution, even
of changes on one side only. Existing folder and database metadata stay local.
The same vault origin is required. New groups including subfolders, empty groups,
order and metadata are added. Groups that already exist keep their local
properties and positions. Deleted local groups, colliding group or entry
identifiers, attachments or custom icons and exceeded profile limits lead to an
abort before writing. Existing files stay unchanged in that case. Users check and
clean up conflict copies with the existing entry editing.
The result is only transferred with **Publish local version**.

Additional Rust test: encrypted entry union, preserved secrets, history,
reopening and repetition, local deletion marking and structure errors.
Qt checks the new action, hiding in the empty vault and cancelling without
effect.
The live test additionally checks merging, reopening, publishing and takeover of
the result by the second synthetic device.

Qualification of this step: 26 Rust checks (plus one crash worker started
exclusively by the parent test), 27 Qt test cases, Clippy with warnings as
errors, complete license and source inventory and RustSec passed. No new
dependencies; the small MIT engine addition is documented with origin and hash.

## Taking over new folders · 2026-10-06

The native sync adds new folders under their existing or previously taken over
parent folder. It keeps metadata and order, including empty folders.
Existing local folders are not moved or renamed. Locally deleted folders block
the whole merge; to restore, a complete earlier version has to be chosen
deliberately. There is no silent revival.
The KDBX hierarchy is preserved; the native collection view is still no complete
editing of the folder tree.

Before the atomic replacement, the broker authenticates and parses the exactly
produced KDBX file again. This also checks combined format and depth limits that
each input file can still comply with on its own. The server protocol and its
permissions do not change; no additional data is transferred.

Check: real KDBX round trip with nested and empty groups and metadata, order,
reopening, conflict copies, repetition, local deletion markings, UUID collisions
in both directions and too deep a union with the active vault unchanged. The
installed HTTPS test additionally uses KeePassXC to create new folders on a
synthetic device and checks their receipt in Lumen.

Acceptance of this step: 27 Rust checks and both Qt check programs with 27 cases
in total passed; the dialog test now waits for reading to finish after
unlocking. Clippy, license and source inventory and RustSec green. No new
dependency. The installed HTTPS test with KeePassXC groups, publication,
takeover and revocation has passed; its test account was removed.

## Background transport · 2026-10-06

In the native server sync, **Enable automatic sync** after the local and current
server versions match. After that, the existing desktop connection service checks
in the regular cycle (30 seconds pause between cycles). Vault has to be neither
opened nor unlocked. It only needs the already stored encrypted KDBX file and the
personal, revocable device connection. No master password is stored or passed on
to this service. The behavior is off by default.

Local changes are transferred with the expected server state. Before sending, a
private UUID receipt is stored atomically: lost responses first lead to querying
this UUID, never to blind repetition. If the outcome stays unclear, publishing
pauses. A changed account, device token or vault directory disables automatic
sync before a new transfer.

New server versions are also checked with SHA256 while locked and stored as
private `sync-incoming-<UUID>.kdbx`. The active file is kept; authentication,
takeover and merging still happen locally in the Rust broker after unlocking.
With parallel changes, publishing stops, while further server versions can be
received. After a deliberate takeover, or merging and publishing, the common
state can be activated again.
**Turn automatic sync off** also works without a server connection. The interface
only reads the status; closing the window does not end the service.
User-defined CLI connection profiles synchronize no personal default vault.

Checks: private file rights and symlinks, off by default without network, sending
once on a lost response, unknown upload, account switch, receiving several server
states and parallel local changes. The installed HTTPS test checks two real KDBX
profiles with ended brokers, upload and receipt, receiving and unchanged active
files on conflicts. No new library or server permission; prerelease and audit
limits stay unchanged.

## Local preview · 2026-10-06

**Review changes** loads the selected version and lets the unlocked local broker
count new entries and conflict copies. Authentication, format and hash checks are
the same as for merging. The preview changes no vault bytes and withdraws no
existing permissions. Titles and credentials stay on the desktop. The dialog
names matching and differing versions; publishing and removing are under **More
options**. The existing conflict copies stay editable separately.

## Browser vault (2026-10-06)

Lumen Server now additionally offers a personal browser view on exactly these
KDBX versions and separate shared vaults. Editing and automatic merging happen
only after local unlocking; contradicting values are kept as conflict copies.
The locked desktop background transport stays unchanged. Shared browser vaults
are not yet a shared native desktop vault.
Passkeys and device PIN/Face ID: [operation and limits](vault-web.md).


Storage update 061: new vault ciphertext goes to the storage assigned to vaults (since update 478 the
normal storage unless another target was chosen); old database ciphertext remains readable until verified migration. Additional encryption of ordinary file objects is opt-in per storage target;
encrypted objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and the stored objects. The
[server backup](server-recovery.md) includes those of external targets only for a destination that has
**Include files from storage locations** switched on; otherwise back up that bucket or folder yourself.
Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
