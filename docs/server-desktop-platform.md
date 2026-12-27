# Lumen as a connected platform

## Current division (24.10.2026)

Lumen Server can be used on its own in the browser and with Lumen Mobile.
Lumen Desktop adds local conversations, files and computer functions. The
desktop launchers for Notes, Projects, Code, Inbox, Audio Studio and Vault now open
shared server apps; they are not second local functional programs.
Confirmed memory entries and local computer capabilities remain separate from this.

Projects connect selected sources, conversations and tasks. There is no global
area selection; ownership and rights go through `data_owner`, see
[Accounts and projects](account-resources.md).
Today's individual contracts: [Notes](notes.md), [Vault](vault-web.md),
[Drive](drive-sync.md), [Devices](device-management.md),
[Device backup](backups.md) and [Mobile](mobile-access.md).
Lumen Mobile is its own app and not part of this repository; this text promises no public service.

## Historical planning and delivery progress of 06.10.2026

Confirmed product clarification of 06.10.2026: Lumen Server is the shared hub
for Lumen Desktops and future collaboration. Web apps are one way in;
a copy of all desktop functions in the browser is not a goal. Web apps already
built and the always-on harness remain usable parts.

## Responsibility

| Area | Server | Desktop |
|---|---|---|
| Identity / collaboration | Accounts, private/shared areas, devices, roles and permissions | Local user profile and deliberately paired server identity |
| Notes / knowledge | Sync states, revisions, shared areas and changes | Native interface, local copy, offline editing and conflict resolution |
| Vault | Encrypted backups; later separate encrypted sync states | Keys, unlocking, editing and local merging |
| Inference / agents | Chosen provider or server-local model, durable tasks, budgets and events | Native interaction; explicitly chosen execution locally or through the server |
| Device administration | Target devices, tasks, rights, progress, schedules and result overview | Checking and executing permitted local capabilities; reporting status and results back |
| Browser | Access to shared resources, assistant and administration | No running desktop required as long as no local device capability is needed |

Shared business logic and protocols are reused. Web, desktop and MCP
get fitting interfaces/adapters; no second independent version of every
business rule. Before an extraction, check whether the existing service can already be used as
an API. No precautionary re-division of all repositories.

## 1. Synchronize notes

Personal notes, shared team notes and confirmed Lumen memory
remain separate areas. Every synchronized item has a stable ID,
origin, revision, area rights and a deletion marker. That is more than the
already existing one-way mirroring of confirmed memory entries.

Offline changes accumulate locally. On reconnecting they are reconciled with the
last revision seen. Two independently changed versions
are both kept in a conflict; no silent overwriting. First goal:
reliable asynchronous reconciliation between several desktops. Simultaneous
character-by-character editing is a later, separate function.

Acceptance: two desktops, offline changes, the same note changed in parallel,
deletion during offline time, withdrawal of rights and restart without data loss.

**Delivered on 06.10.2026:** personal Markdown note synchronization with its own
device capability, switched off by default, and activation in native Knowledge.
Two isolated installed native clients checked over the running HTTPS server:
web/offline conflicts, deletion against change, persistent checkpoints and
revocation. The editor stays usable during reconciliation. Team areas,
attachments and shared live editing remain open. [Details](note-sync.md).

## 2. Synchronize and back up the Vault

**Backup:** versioned restore points, for example in case of loss or
damage. The existing restic/KDBX backup path remains responsible for this.

**Synchronization:** keeping the same vault current on several devices. A
separate encrypted synchronization path with version check is necessary; the backup
is not reinterpreted as the working state. The master password and decrypted
vault contents are not stored on the server for this. On parallel
changes, both encrypted versions are kept; merging
takes place after local unlocking with a checked format/version contract.

**Jointly used vault:** its own later management of sharing and keys.
Another server user or administrator does not gain access to personal secrets
merely through their role. A browser password manager is not
a prerequisite for this and is not built along automatically.

Acceptance: loss of a device, conflict of two vault versions, aborted upload,
tampering, revocation and restoring an earlier version. Only after that
offer personal vaults for synchronization.

**First manual flow delivered on 06.10.2026:** its own encrypted
version storage, separate device capability `vault_sync`, native publishing
and deliberate adoption of complete versions. Competing versions are kept on
the server; the displaced local version is additionally kept durably as an
encrypted copy. Decryption and integrity check exclusively in the
existing Rust broker. Two isolated installed profiles checked over real HTTPS.
Conservative local merging of entries, including new folders,
exists. Opt-in background transport through the desktop connection service
sends local changes and receives new encrypted versions even with
a closed/locked Vault. Adoption/merging stays local and manual;
automatic conflict resolution and shared vaults remain open;
the existing prerelease/audit limits continue to apply. [Details](vault-sync.md).

## 3. Obtain inference from the server

Lumen Desktop gets a simple execution choice: on this device or through
the connected server. Provider/model are set up on the server;
provider credentials do not have to be copied to every desktop. The server
can use a cloud provider or a local model reachable by it.
This does not mean that every installation automatically hosts a GPU model.

Reuse the existing task handover to show server-side conversations, streaming,
cancellation, history and errors in the native interface. A bare
general provider proxy is needed only if a concrete client contract
requires it. Execution and transmitted context remain recognizable. On failure,
no secret switch to another provider or to local secrets.
User rights, quotas and chosen sources apply to every call.

Acceptance: two users with separate contexts, two desktops of one user,
streaming/cancellation, resumption, server failure and no provider key on the client.

## 4. Administer one or several desktops

Device overview with reported capabilities and versions. First reading
diagnostics, then explicitly permitted actions such as Lumen updates, checking or
restarting services and defined system tasks. An action can address individual devices
or a deliberately chosen group. Each device has its own status, result,
idempotency ID, expiry time and resumption; an error does not automatically start
already successful devices again.

Distinguish personally paired devices from administratively managed devices.
Ownership, delegated administrator role and permitted capabilities are explicitly
defined. Rules may permit recurring work within a clear scope;
do not ask again at every permitted sub-step. New powers or
another target scope need a fitting approval. A server admin receives
no automatic authority over every signed-in desktop.

Reuse native system/app adapters and MCP tools. Device groups,
update rings, diagnostic packages and repetition of failed targets belong to the
server; local execution and necessary operating system rights stay with the agent.
No arbitrary shell text as a substitute for a defined management capability.

Acceptance: several synthetic devices, one offline, one with an error, withdrawal of rights,
double delivery, restricted administrator and traceable partial results.

**First multi-device step delivered on 06.10.2026:** deliberate selection of your own
desktops, shared reading diagnostics with separate results, expiry times and
idempotent receipts. Targeted repetition of failed/expired targets,
without asking successful devices again. Existing native preview/approval
remains. Delegated administration, updates/service actions and fixed groups
remain further steps. [Contract and check](device-diagnostics.md).

## Order

1. Reconcile existing capabilities and data ownership against these contracts;
   cleanly finish setup, operation and the checks already begun.
2. Specify server inference as a normal desktop execution and reliable note synchronization
   and deliver them in small complete flows.
3. Encrypted vault synchronization with conflict/restore check.
4. Device management for several targets with delegated rights and fixed actions.
5. Extend shared areas and further collaboration from concrete usage scenarios.
   Real-time editing, shared vaults and additional web apps are
   prioritized separately.

New goals replace no security, license, update or restore acceptance.
This plan considers existing features neither removed nor already
fully synchronized. The respective current state is in CAPABILITIES.md.

## Delivered first inference step · 06.10.2026

Native Lumen conversations (also in Files) and Lumen Search have an explicit
choice **This device / Lumen Server · text conversation**. The default stays this device.
It uses the existing HTTPS device pairing, `tasks` permission and
server tasks. No provider keys, additional model installation or
second agent implementation on the client.

- Only typed text is transmitted. Local attachments/structured local
  selection are rejected in this step; the draft is kept during the
  attachment check. Local memory, Vault and working directories
  are not sent along automatically. Memory entries already confirmed on the server
  continue to apply under its existing rules.
- History of the last five server conversations, follow-up tasks via `parent_id`,
  display of the last ten message pairs according to the existing server contract.
  Available interim states are queried every 1,2 seconds; no new
  token streaming proxy. Older conversations are still in the web interface.
- Before transmission, only a UUID is saved as an open receipt. If the
  response is lost, the task is searched for via this UUID, never automatically
  created anew. “Check server connection” and “Check transmission” in the history
  allow it to be resolved even after a restart. Without server confirmation
  the status remains explicitly unknown; new conversations are a deliberate
  decision of the user. Open receipts contain neither prompt nor token.
- Cancellation before confirmation is noted until the actual task identifier
  exists. Closing alone ends no server task. Another account
  or a newly paired connection does not get old conversation identifiers.
- Desktop persona, local tool approvals and local way of working are
  disabled in server mode; the server configuration and server rights apply.
  The server offers its own [personas](personas.md) with the same desktop templates;
  the personal server profile also applies to these answers.
  Separate background agents and screen companion stay local; local
  file actions still need execution on this device.

Check: nine server contract checks (incl. withdrawal of rights, foreign user,
idempotency and history), 17 native regression tests, additional English
widget/QML check. The earlier live script against the Python server
(installed client version, real queue, late cancellation) has been removed since R26. The live result test
uses the deterministic backup report and claims no new
model qualification; real engine/model checks are in `test_engine_live.py`.

Still open for the full inference acceptance: deliberate context/file takeover,
loading older history directly in the native client, full integration of the
server-side approvals and model selection, and a combined native test with
two desktops and a real model. Note and vault synchronization remain separate
work packages; this connection synchronizes no notes or passwords.

## Wake-on-LAN extension · 06.10.2026

Offline devices can, after explicit setup, be woken through another device of your own
that is switched on in the same network. New sender capability `wake`,
switched off by default; fixed packet sender without shell commands or
free network access. The existing HTTPS connection is enough, even with a VPS.
Send confirmation and renewed connection of the target stay separate. No PXE,
operating system reset or automatic repetition on an unclear result.
[Setup and contract](wake-on-lan.md).


## Extension of 06.10.2026

- Version reports, stored device groups and targeted delegated administration
  with fixed service/Lumen update actions have been delivered. Schedules store
  the selected targets and checked revision, with separate receipts.
  [Contract](device-management.md). Installed connector verified over real HTTPS
  with a purely reading service check.
- Personal note synchronization can, after renewed explicit activation, run through
  the connection service even while Knowledge is closed.
- Native server conversations load further conversation pages and older messages.
  Explicitly selected UTF-8 text files are passed as immutable server files; local
  paths stay local. The server takes what one request holds (8 MB together, as for
  any chosen contents); the desktop program itself still stops at 60 KB. Binary
  formats and screenshots are not yet connected as conversation context.
- The model choice applies per task and changes no server credentials. The additional
  capability `approvals`, switched off by default, permits native confirmation
  of concrete note suggestions; service approvals additionally require `services`.
  The existing checks for revision, expiry and repeated confirmation apply.
  The native suggestion confirmation also checks the original Code device
  and source rights, recorded conversation contributions and still valid MCP access.
  Your own explicitly confirmed note revisions remain usable as follow-up steps;
  manual foreign changes, withdrawn sources and ended MCP approvals block
  the adoption. The check repeats no external tool call.
  Task-bound service approvals reserve the confirmed call before the
  HTTPS access. After a browser abort, its result is still
  logged. An unclear write outcome stays `uncertain` and is not
  repeated automatically; a task still waiting is continued exactly once.
