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
| install your own instance | [Install with one command](#install-with-one-command) or [build from source](../deploy/container/README.md#simple-installation-from-the-repository) |
| use an existing server | get the server address and a personal invitation from the operator |
| change or recover your password | [Keeping access to your account](account-access.md) |
| operate an instance | [Container operation](../deploy/container/README.md), [source code path and operation](../deploy/README.md) |
| connect a device | [Mobile](mobile-access.md), [devices and data shares](device-data-access.md) |
| open Lumen away from home | [Private access with Tailscale or NetBird](remote-access.md) |
| understand which data is shared | [Accounts and resources](account-resources.md), [security limits](../SECURITY.md) |

## Install with one command

Use a 64-bit computer with an Intel or AMD processor (x86_64), SSE4.2 and Linux kernel 6.12 or newer
for isolation (Landlock ABI 6). Ubuntu 26.04 LTS and Debian 13 have a recent enough kernel.
Without AVX2 (older and many low-power processors) reading aloud and speech recognition are slower, speech recognition
several times: dictation, voice messages, meeting transcripts, long recordings and reading long texts aloud can hit
their time limit.
Lumen runs on Linux only. It does not run on Windows or macOS. Run the command on the Linux server.
Under WSL2, other devices cannot reach this server at its internal IP address. Install Lumen directly on a Linux computer for access from your home network.

If your kernel is too old, the installer tells you what to do. It never changes the kernel itself.

- On Ubuntu 24.04 run `sudo apt install linux-generic-hwe-24.04` and reboot.
- On Debian 12 install the `linux-image-amd64` kernel from Debian Backports (`bookworm-backports`) and reboot.
- On other systems, use Linux 6.12 or newer. The kernel package is `linux` on Arch Linux and `linux-cachyos` on CachyOS.

On Debian 12 the old `docker-compose` is not enough. Lumen needs `docker compose`.
On Debian 12 install `docker-compose-plugin` from the official Docker repository for Debian.
Check that `docker compose version` works.

The Docker package [sizes the worker for your computer](storage.md#docker-resources).
On a machine with less than 4 GB of RAM, the installer warns you.

> This computer has less than 4 GB of RAM. Installation will continue, but tasks may run out of memory.

To sign in with a Google account, use HTTPS on a public domain. Google does not accept an IP address or a home network name.
You only need to reconnect after seven days if your Google app is set to **External** and **Testing**.
Neither requirement applies to Gemini with an API key. See the [Google setup guide](remote-mcp.md#google-drive-docs-and-calendar).

Choose your address before installing. The default is the IP address of the server, which must stay the same.
For example, if your home server uses `192.168.1.20`, the installer reminds you before setup and again at the end.

> The IP address 192.168.1.20 must stay the same, or you will not find Lumen after a restart. At home, reserve it in your router.

Use the actual IP address of your server. On a cloud server the detected address may be internal.
Use `--origin` for a different address or [your own domain](../deploy/container/README.md#making-it-reachable-from-other-devices).
Running the command again keeps the saved address.

```sh
wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash
```

For your own domain, point DNS at the server, make sure its HTTPS port is reachable and use this command instead.

```sh
wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash -s -- --origin https://lumen.example.org --email me@example.org
```

The command checks the downloaded package and the computer before installing Docker Engine and Docker Compose
on Ubuntu 26.04 or Debian 13 if needed. Other Linux systems need a working system Docker service with Docker Compose
(`docker` and `docker-compose` on Arch Linux and CachyOS). Open the private setup link printed at the end; on a
computer with its own screen it opens in your browser by itself.
Without `sudo`, use the root account for administration. Sign in as administrator (root), then run `/srv/lumen/lumen status`.
See [the installation guide](../deploy/container/README.md) for certificates and further steps.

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
- [Server updates and private releases](server-updates.md), [host commands](host-console.md), [server backup and recovery](server-recovery.md)
- [Staging desktop simulator](staging-desktop-simulator.md), [app diagnostics](app-diagnostics.md)

## Older plans and test reports

Design and acceptance documents, where they are kept here, remain for provenance,
decisions and migration limits. Their status is stated on each page.

A documented plan or a single green test means neither a completed
overall implementation nor a current production installation. For usage, use
the guides linked above first.
