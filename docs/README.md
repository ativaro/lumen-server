# Lumen Server · documentation

Lumen Server brings conversations, personal content and tasks together in the browser.
Desktop and Mobile can be added with targeted data shares. The server's source code
is public; Lumen Mobile is its own app and not part of this repository.

This navigation separates current usage from development contracts and old
delivery evidence. A date in a test report describes the test state at that
time; it does not promise that a server running today has the same version.

## Getting started

| You want to … | Entry point |
| --- | --- |
| know what Lumen can do | [Get to know Lumen Server](../README.md), [features and limits](../CAPABILITIES.md) |
| install your own instance | [Build it yourself with `./lumen install --build`](../README.md#build-from-source); [with one command, without building](../README.md#install-with-one-command) |
| use an existing server | get the server address and a personal invitation from the operator |
| change or recover your password | [Keeping access to your account](account-access.md) |
| operate an instance | [Container operation](../deploy/container/README.md), [source code path and operation](../deploy/README.md) |
| connect a device | [Mobile](mobile-access.md), [devices and data shares](device-data-access.md) |
| understand which data is shared | [Accounts and resources](account-resources.md), [security limits](../SECURITY.md) |

## Working with Lumen

- [Assistant tools](assistant-tools.md), [Personas](personas.md)
- [Projects and tasks](projects.md), [project material and conversations](project-conversations.md), [project journal](project-journal.md)
- [Notes](notes.md), [editing notes](notes-rich-web.md), [memory and learning](memory/README.md)
- [Files](files.md), [file sources](files-sources.md), [Drive and folder sync](drive-sync.md), [photos](pictus-integration/library.md)
- [Reader and Compose](apps.md), [Inbox](inbox.md), [Calendar](calendar-contract.md), [Household](household-contract.md)
- [Code collection](code-automation.md), [Code & Automation](code-automation-v3.md), [controlling tasks](task-control.md)
- [Audio](media-contract.md), [voices and speech](voice-contract.md), [notifications](notifications.md)
- [Vault in the browser](vault-web.md), [syncing the Vault with devices](vault-sync.md), [Backups](backups.md)

## Devices, shares and storage

- [Desktop/Mobile rights](device-data-access.md), [disconnecting a device and keeping data](device-disconnection.md)
- [Device management](device-management.md), [diagnostics](device-diagnostics.md), [Wake-on-LAN](wake-on-lan.md)
- [Setting up storage targets](storage.md), [storage limits](storage-safety.md)
- [Synchronisation limits](sync-security.md), [older note sync](note-sync.md), [memory sync](memory/sync.md)
- [Vault passkeys](vault-device-unlock.md), [mobile Vault](vault-mobile-unlock.md), [remote unlocking and MCP](vault-mcp-sessions.md)
- [Native server connection](server-desktop-platform.md), [handovers between apps](handoffs.md)

## Operation and development

- [Access matrix](access-matrix.md), [engine isolation](engine-isolation.md)
- [AI and search model dependencies](dependencies.md), [setting up the search model](memory/installation.md)
- [Models on your own computer or server](local-models.md)
- [MCP](remote-mcp.md), [delegated services](service-access.md), [service checks](service-checks.md), [Infrastructure](infrastructure.md)
- [Server updates and private releases](server-updates.md), [host commands](host-console.md), [server recovery of older installations](server-recovery.md)
- [Staging desktop simulator](staging-desktop-simulator.md), [app diagnostics](app-diagnostics.md)

`deploy/recovery.py` handles the export/restore of older source installations.
Current container installations use the separate Rust updater.
Existing runtime data and private keys are never migrated or reset by a
documentation correction.

## Older plans and test reports

Design and acceptance documents, where they are kept here, remain for provenance,
decisions and migration limits. Their status is stated on each page.

A documented plan or a single green test means neither a completed
overall implementation nor a current production installation. For usage, use
the guides linked above first.
