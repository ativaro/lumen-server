# Lumen Server · current feature set

Documentation as of 2026-10-24. This overview describes the published
source state and its limits. It does not claim that every installation
already uses the same version.

Lumen Server is the shared foundation for personal content, conversations and
tasks. It works in the browser, also without the desktop. Lumen Mobile and Desktop
can be added with explicitly granted rights. Lumen Mobile is its own
app and not part of this repository; no public service follows from it.
Lumen Server is licensed under [AGPL-3.0-only](LICENSE).

| Area | Available today | Limit / authoritative guide |
| --- | --- | --- |
| Installation | Build it yourself with `./lumen install --build`; one command installs Docker from Ubuntu and a verified package with fixed container images and switches on the update service; guided account, AI, storage and device setup | Ubuntu Server 26.04 LTS (x86_64, SSE4.2, two cores or more) for the one command; no DNS installer. [Installation](README.md#installation) |
| Accounts | Personal accounts, invitations, passphrase with change in the settings, recovery codes, optionally TOTP, a [password link from the administration or the server](docs/account-access.md) | No general passkey sign-in or SSO. [Security](SECURITY.md) |
| Interface | German/English, themes and narrow views | Panorama is the binding design standard; no blanket promise that every old view has been fully converted. |
| Lumen / Conversations | Conversations that can be continued, files as context, native domain tools, weather with place lookup; keep writing in the browser while Lumen works (read before the next step) | A model and specific permissions are required. [Tools](docs/assistant-tools.md) |
| Projects | Materials, conversations and tasks with their own shares and drafts | No global workspace. Original resources keep their rights. [Projects](docs/projects.md) |
| Notes | Rich text, collections, tags, revision-protected changes and AI permissions | The current desktop opens the server app; the older note sync has its own contract. [Notes](docs/notes.md), [older sync](docs/note-sync.md) |
| Memory | Confirmed memory entries, learning options, text search and local search by meaning | A search model grants no additional data rights. [Memory](docs/memory/README.md) |
| Drive | Versioned files, folders, preview, search, shares and selected desktop folders | Synchronisation is not a backup. [Drive](docs/drive-sync.md) |
| Photos | Photo library from Drive, albums, metadata, previews, analysis and locked folder | Formats, analysis models and browser codecs have their own limits. [Library](docs/pictus-integration/library.md) |
| Reader / Compose | Read PDFs and save passages; translate, rephrase and correct texts | A separate PDF processing path is implemented in the source code; checks with real providers and containers and the delivery checks remain separate approval steps. [Apps](docs/apps.md) |
| Inbox / Calendar | IMAP/SMTP, attachments, drafts, CalDAV and permitted changes to appointments | Sending and changes need the respective permission. [Inbox](docs/inbox.md), [Calendar](docs/calendar-contract.md) |
| Code & Automation | Tools, sandboxed apps, block workflows, manual starts and approved automatic starts | No arbitrary access to the host shell or credentials. [Workflows](docs/code-automation-v3.md) |
| Tasks / Routines | Durable queue, cancellation, progress, schedules and events | Rights, quiet time, limits and the necessary permissions stay in force. [Task control](docs/task-control.md) |
| Audio | Recording/upload, transcription, summary, dictation and voice dialogue | Suitable models and resources are required. [Audio](docs/media-contract.md) |
| Household | Contracts, devices, receipts, events and deadlines | Linked files keep their own access rights. [Contract](docs/household-contract.md) |
| Notifications | Shared read status, archiving, snoozing and reminders | Desktop popup rules and mobile delivery are separate transport paths. [Notifications](docs/notifications.md) |
| Vault | Encrypted personal/shared Vaults, web/device unlock and separate shares of secrets | Unlocking the Vault does not replace the permission for an action, nor a server sign-in. [Vault](docs/vault-web.md) |
| Backups | Its own menu item, encrypted device backups, catalogue and limited restore grants | A device backup and a full server restore are different things. [Backups](docs/backups.md) |
| Devices | Desktop and mobile, rights management, disconnecting/orphaned data sets and targeted data shares | Connecting does not copy all data automatically. [Devices](docs/device-disconnection.md) |
| Diagnostics / Wake-on-LAN | Approved fixed diagnostic and management actions, sent by one of your own devices | No hidden full access to local programs or arbitrary commands. [Management](docs/device-management.md) |
| MCP / Services | Device-bound MCP tools and checked delegated service actions | No general OAuth MCP directory service. [MCP](docs/remote-mcp.md), [Services](docs/service-access.md) |
| Infrastructure | Other IT systems over SSH, the web interface of a service connection or existing remote MCP connections: state check, findings, facts read in; inventory of the environment in nine areas (Compute, Storage, Network, Security, Services, Backup, Workplaces, Environment, Cloud), by what the components do, separated into systems and the services they provide (shares, mounts), read in through the systems; sources (cluster, virtualisation, cloud account); a Notes collection “Infrastructure” with one note per system (profile, change log with changes, checks and incident reports; its tasks as links into the app) and one per task (one section per system, approval per system; listed in the app and found by search, not listed in Notes); run tasks (commands per system that the owner has approved), described freely or drafted from one of 19 templates, repeatedly on one or more systems, by hand or on a schedule (daily, weekly, monthly at 7:00); changing commands and calls of approved tasks only if the owner permits each execution; actions on a component in the inventory (Start, Stop, Restart, also for several components one after another; Create restore point, Revert to restore point with a way back, Delete with the name typed in, each one singly; as lines of the approved task “Control”, with the click on “Run” the owner permits exactly these lines, followed by a check), deploying a new component on a system (a line of the approved task “Deploy”, with the click on “Create” the owner permits exactly these lines) and operation per component; emergency stop | Build step 4: reading without asking, changes only on systems that have been enabled and only with permission in the browser; no dry run, no maintenance window, no change without permission (not on a schedule either), no regular state check; MCP systems stay read-only. [Infrastructure](docs/infrastructure.md) |

## Data and execution model

Accounts, resource rights, projects, device capabilities and explicit
AI permissions are independent boundaries.
[Account-related resources](docs/account-resources.md).

A native Rust service and PostgreSQL manage data and rights. Durable tasks
are carried out by a separate native worker. OpenCode is a pinned,
sandboxed engine. Optional storage targets must not block chat and
settings. [Security](SECURITY.md).

For installation, everyday use, development and historical evidence there is a
[shared documentation entry point](docs/README.md).
