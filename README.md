# Lumen Server

Lumen Server is a self-hosted digital workplace with a built-in, proactive AI agent. You run it on your own Linux machine and open it in a browser. Conversations, notes, files, photos, mail and calendar, chat and meetings, projects and routines are in one place, and you and the AI work with the same information, projects and tools, as far as you allow it.

Lumen keeps working on its own in the background on your server, even when your browser is closed or your computer is switched off. You choose which AI model may read your content.

Lumen sees only what you share with it. A mail is sent, and edits to existing notes and entries in its memory take effect, only after you say yes. Appointments it can add and change itself; where it has to ask first, it waits for your yes.

Lumen Server works on its own in the browser. Two companions can connect to it, with rights you grant for each device:

| Part | What it is | License |
| --- | --- | --- |
| **Lumen Server** (this repository) | The server and its web apps | [AGPL-3.0-only](LICENSE) |
| **Lumen Desktop** | Connects your Linux computer to the server. Today it runs on Arch Linux and CachyOS with KDE Plasma; for everything else the browser is enough. Source: [github.com/ativaro/lumen](https://github.com/ativaro/lumen) | GPL-3.0-only |
| **Lumen Mobile** | A separate app. It is not part of this repository. | Lumen EULA |

The interface is available in German and English. The [documentation index](docs/README.md) lists the in-depth documentation.

## What works today

Names below are the names in the English interface. The main navigation holds Conversations, Chat & Meet, Inbox, Notes, Projects, Code & Automation, Infrastructure, Bookmarks, Audio Studio, Drive, Photos, Vault and Backups. Other apps open from inside these. [Capabilities and limits](CAPABILITIES.md) gives the full list.

- **Conversations**: talk to Lumen, continue earlier conversations, use files as context. Lumen works with the tools of the other apps under your rights. It can schedule its own later start (a "wake-up"), hand reading and research to subtasks and use a sandboxed shell of its own. [Assistant tools](docs/assistant-tools.md)
- **Compose** (from Conversations): translate, rewrite or correct text. [Apps](docs/apps.md)
- **Projects**: bring material, conversations and tasks together for one undertaking and share the project with other accounts. Linked originals keep their own permissions. [Projects](docs/projects.md)
- **Notes**: rich text, collections, tags and search. Concurrent edits are detected instead of overwritten. You decide for each note whether Lumen may use it. [Notes](docs/notes.md)
- **Memory** (Settings → Memory & learning): confirmed memories that Lumen may use later, kept apart from notes. You can review and delete them. Search finds stored content by text and by meaning, and the meaning search runs locally on the server. [Memory and search](docs/memory/README.md)
- **Drive**: versioned files and folders with preview, search and sharing. In Trash, review the files and versions before permanently deleting selected files or emptying your personal trash. Update connected desktops to 1.2.0-270 or later first to keep folder sync running. Keep a separate backup. [Drive](docs/drive-sync.md)
- **Reader** (open a file in Drive): read PDFs and Office or OpenDocument files without downloading them, and save pages and passages. Macros are not run. [Document reading](docs/document-reading.md)
- **Photos**: a library built from a Drive folder, grouped by the month the pictures were taken, with uploads of many files at once, albums, previews, search and a separately encrypted locked folder. Recognition of people and subjects runs locally once its models are set up. [Photos](docs/pictus-integration/library.md)
- **Inbox** and **Calendar**: mail over IMAP and SMTP, calendars over CalDAV, and native calendars you can share with other users. Gmail, Google Calendar and Google Contacts connect through your own access at Google, and Lumen guides you through setting it up; signing in with a Google account needs HTTPS on a public domain. Sending a mail needs your approval of the specific draft. Lumen adds and changes appointments itself, also with other providers, and cancels them in Lumen calendars: at once in a conversation you are watching in which it has read no appointments and nothing from others, otherwise after you allow it. With other providers this cannot be taken back. [Inbox](docs/inbox.md), [Calendar](docs/calendar-contract.md)
- **Chat & Meet**: chat with other people on your server, one to one or in groups, in the browser and on connected devices that hold the right "Chat & Meet". Replies, replies in a thread, reactions, pinned chats, and marks that group messages by topic. Search also finds what is inside shared files and notes. What you send into a chat from the other apps can be read there by everyone in the chat and by their Lumen. The manager of a group can invite a guest without an account, who reads and writes text in that group. Lumen reads a chat when you ask it to and writes there only after you allow that exact text. Meetings with audio, video and screen sharing come with the installation from the one command; other installations need a LiveKit server that you run. With speech recognition set up, an optional transcript can lead to minutes. [Chat & Meet](docs/apps.md)
- **Code & Automation**: reusable tools, small apps built in a conversation, and flows made from building blocks. Generated apps run sandboxed. They do not get network access, credentials or access to other apps automatically. [Code & Automation](docs/code-automation-v3.md)
- **Routines** (from Code & Automation): recurring tasks that run at a time, at an interval or on supported events, also while your browser is closed. Your permissions and quiet time still apply. [Task control](docs/task-control.md)
- **Audio Studio**: upload or record audio, transcribe it on the server once the speech model is installed, and turn text into listening scripts. [Audio](docs/media-contract.md)
- **Devices & contracts** (from Projects): keep receipts, contracts and deadlines. A deadline reminds you once by itself, on the day of its lead time and after your quiet time, or on the date itself if that day has already passed. Reminders do not cancel contracts, pay anything or send a message. [Household](docs/household-contract.md)
- **Vault**: personal and shared password vaults. They are decrypted in the browser, and the server stores only encrypted versions. Lumen can use a secret only after you confirm the specific action. [Vault](docs/vault-web.md)
- **Backups**: an overview of encrypted device backups, with versions, checks, storage use and restore requests. The key stays with you. [Backups](docs/backups.md)
- **Infrastructure**: keep track of other IT systems you enter, with read-only checks over SSH or their web interface, findings and plans. Changes need your yes in the browser. [Infrastructure](docs/infrastructure.md)
- **Bookmarks**: a start page with tiles for your own services, their status and a sentence from Lumen. [Apps](docs/apps.md)
- **Notifications**, **Tasks** and **Today**: one place for notices and reminders, a list of all runs with status and diagnostics, and an overview of the day. [Notifications](docs/notifications.md), [Task control](docs/task-control.md)

Settings holds your account, AI & models, storage, devices, server updates, About and more.

## How it is built

The server runs as a few containers, described in [`deploy/container/compose.yaml`](deploy/container/compose.yaml).

| Service | Role |
| --- | --- |
| `web` | Caddy. It serves HTTPS and the web app (React, TypeScript) and passes requests on to `api`. |
| `api` | `lumen-backend api`, a Rust service: the API, the device connection, the MCP tool endpoint and the entry point for device backups. |
| `worker` | `lumen-backend worker`, a Rust service: the job queue and clock. It starts OpenCode, the engine that talks to your model provider, in a sandbox per account. |
| `code-runtime` | The code service for Code & Automation projects and Lumen's own shell. It runs in a Landlock and seccomp sandbox. |
| `db` | PostgreSQL. Access to resources is checked there per person (row-level security). |
| `rest` | A restic rest-server, append-only, that stores encrypted device backups. |
| update service | Optional, separate Rust service in [`updater/`](updater). It is the only part with Docker access. |

`worker` and `code-runtime` share the network of `api`. Only `web` publishes a port. Lumen Desktop and Lumen Mobile connect to the same web address over HTTPS.

| Directory | Contents |
| --- | --- |
| [`web/`](web) | The web app |
| [`rust/`](rust) | The `lumen-backend` program (API, worker, code service) and further Rust programs |
| [`server/`](server) | Tool contract, skills, SQL migrations and data files |
| [`updater/`](updater) | The update service |
| [`deploy/`](deploy) | Dockerfiles, Caddy configuration, installer, Helm chart |
| [`docs/`](docs) | Documentation |

## Installation

There are two ways, and both end in the same installation: one command on a server, which downloads prebuilt, checked images (the main way), or building the images yourself from this repository.

### Install with one command

You need:

- A computer with **Ubuntu 26.04 LTS (Server or Desktop) or Debian 13** (x86_64; with less than 4 GB of memory the installer warns and goes on). Other Linux systems with Docker Engine and Docker Compose work too. Windows, macOS, ARM and rootless Docker do not, and under WSL2 other devices cannot reach the server.
- A processor with **SSE4.2**. Without AVX2 (older and many low-power processors) Lumen runs too, but reading aloud and speech recognition are slower, speech recognition several times: dictation, voice messages, meeting transcripts, long recordings and reading long texts aloud can hit their time limit. In a virtual machine, set the processor type to "host". Reading aloud also needs 8 GB of memory in the server and `LUMEN_WORKER_MEMORY` of at least `6g` in `.env` (the default is half of the computer's memory, at least `4g`).
- **Linux kernel 6.12 or newer** (Landlock ABI 6) for the sandbox of the AI engine. Ubuntu 26.04 LTS and Debian 13 have a new enough kernel. If the kernel is too old or Docker Compose is missing, the installer says what to do; [the documentation](docs/README.md#install-with-one-command) has the steps for Ubuntu 24.04 and Debian 12.
- Room for Docker, updates and your own content: 20 GB of free disk space is a good start. Drive accepts new files while a tenth of the disk stays free, at least 2 GiB and at most 10 GiB, and an update keeps the previous version beside the new one (from 2026.12.14 to 2026.12.15 about 3.0 GB). On a fresh server the installation uses about 6.5 GiB, the seven images and OpenCode included. While nothing runs, the whole machine needs about 1.6 GiB of memory, about 500 MiB of it for the meaning search, which all accounts share. Tasks that run programs need more (2.4 GiB at the peak in our measurement).
- For meetings from other devices: ports 7881/TCP and 7882/UDP reachable, besides the web port (Lumen takes the next free pair if one is in use). See [Meetings](deploy/container/README.md).
- Internet access (GitHub and `ghcr.io`). The images are public: no account and no access key are needed, and nothing is built. A fresh installation downloads about 2.2 GB of images, and about 120 MiB of system packages for Docker if it is missing. Without the download the command takes about a minute on two processor cores.
- At its first start Lumen also downloads OpenCode, the program that carries out its model runs, from its makers on GitHub (about 130 MB); their terms apply to it. Tasks wait until it is there and then start by themselves, and Lumen shows how far it is. If the server cannot download it, copy `opencode-linux-x64-baseline.tar.gz` of the version named in [the third-party notices](THIRD_PARTY_NOTICES.md), unchanged, into the engine folder: `sudo install -m 0644 opencode-linux-x64-baseline.tar.gz /srv/lumen/instance/app/code-runtime/engine/` (another data folder has `app/code-runtime/engine/` in it). Lumen picks it up within five minutes. See [OpenCode](deploy/container/README.md#opencode).

Copy this into a terminal on the server and press Enter. If it asks for a password, it is the one you sign in with; on a Debian without `sudo` it is the `root` password.

```sh
wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash
```

The command downloads the installation package of the [latest release](https://github.com/ativaro/lumen-server/releases/latest) and checks its checksum. Then it checks processor, SSE4.2 and kernel within seconds and, if one of them does not fit, names the reason in one sentence. It installs Docker and Docker Compose (and `curl`) from the Ubuntu or Debian package sources if they are missing, sets Lumen up in `/srv/lumen` (the data lives in `/srv/lumen/instance`) with the prebuilt images from `ghcr.io/ativaro`, and switches on the update service. At the end it prints the next steps with your setup link (`https://…/#setup=…`). The address is the IP address of the server. On a cloud server that can be the internal one; then give the right address with `--origin`. The messages follow the system language: German if `LC_ALL`, `LC_MESSAGES` or `LANG` (the first of them that is not empty) begins with `de`, otherwise English.

An own domain is optional. Point DNS at the server and make sure the HTTPS port is reachable:

```sh
wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash -s -- --origin https://lumen.example.org --email me@example.org
```

Running the command again is safe: it replaces neither your data nor your keys, and it keeps the address the server already has. If the installation was interrupted (power cut, lost connection, full disk), run the same command again.

Then, in a browser on any device in your network:

1. **Open the address.** Open the setup link the command printed. It is meant for you only. Without an own domain (the normal case) the browser warns once, because Lumen issues its certificate itself: click **Advanced**, then **Proceed** (the wording differs between browsers).
2. **Set up this device.** Choose your language at the top and click **Set up this device**. Download your server's certificate there and follow the few steps for Windows, macOS, Linux, Android or iPhone/iPad, then restart the browser: the warning is gone. Do this once on every device; the link is also on the sign-in page. No command on the server is needed. Lumen Desktop does not need this step: it receives the certificate with the connection link (Lumen Desktop 1.2.0-280 or newer). With an own domain you skip this step entirely.
3. **Create your account** with a long passphrase. If you restarted the browser before that, open the setup link again. After the first administrator account exists, the initial setup is closed.

The server runs from `/srv/lumen`; see [Day to day](#day-to-day). The full guide, with internal HTTPS addresses, operator settings and troubleshooting, is [`deploy/container/README.md`](deploy/container/README.md).

#### What you download, and how to check it

- **The package:** the file `lumen-server-<revision>.tar.gz` of the latest release of this repository, with its `SHA256SUMS`. `install.sh` (in this repository) refuses a package whose checksum does not match.
- **The images:** the services run from images in `ghcr.io/ativaro`. The package names each one by its digest.
- **OpenCode:** it is in none of these images. The server downloads the release that [`deploy/engine/upstream.json`](deploy/engine/upstream.json) pins from [its makers](https://github.com/anomalyco/opencode/releases) and starts it only if size and checksum match.
- **The update channel:** the file [`release.json`](release.json) at the root of this repository names the current release and its image digests. It is signed. The package brings the address of the channel and the public key [`release.pub`](release.pub), and the update service accepts only a release whose Ed25519 signature matches that key (see [Server updates](docs/server-updates.md)).
- **The key:** the SHA-256 fingerprint of the public key (its DER form) is

  ```text
  5a3d88de57f22d9e6b87af64f93ae61aacf8c0452ddf79a110ac62844e910daa
  ```

  Compare it, and compare `release.pub` in this repository with the one in the package (`/srv/lumen/release.pub` after the installation):

  ```sh
  openssl pkey -pubin -in release.pub -outform DER | sha256sum
  ```

#### Source code of the third-party software

The images contain free-software programs of other projects, for example Debian and Alpine packages and FFmpeg. [`licenses/SOURCE-OFFER.txt`](licenses/SOURCE-OFFER.txt) names what the source set holds. The set is offered free of charge as the image `ghcr.io/ativaro/lumen-sources` (one tag per release, named after its revision, and `latest`). You need Docker and no account:

```sh
docker create --name lumen-sources ghcr.io/ativaro/lumen-sources:latest x
docker cp lumen-sources:/SHA256SUMS .
for folder in $(awk '{split($2, part, "/"); print part[1]}' SHA256SUMS | sort -u); do docker cp "lumen-sources:/$folder" .; done
sha256sum -c SHA256SUMS
docker rm lumen-sources
```

The image holds only these files and is never started; `x` is a placeholder for the command that `docker create` asks for. Copy the folders one by one, as above: `docker cp lumen-sources:/ .` also brings files and folders that Docker adds to every container. The set has the folders `debian`, `alpine` and `extra` and one folder per image with its `packages.txt`. It takes several GB.

### Build from source

Instead of the one command you can build the images yourself. This needs, besides the processor and kernel above:

- Docker Engine running as a system service, with Docker Compose and Docker Buildx, and your user allowed to use it. On Ubuntu the packages are `docker.io`, `docker-compose-v2` and `docker-buildx`.
- Internet access for the public build dependencies. Among them is the full 1.13 GB text model for photo search; the server image contains only the compact search files (331 MB). Python and Node are not needed on the host.

The images are large and take several GiB. An image you build yourself contains OpenCode. ARM, rootless Docker and a Docker engine on another machine are not supported.

In a clone of this repository:

```sh
./lumen install --build
```

The installer works in four steps:

1. Checks Docker, processor and kernel.
2. Builds the images (API, web, code runtime and backup service) and pulls the PostgreSQL image.
3. Prepares a private installation: keys, database password and data folders.
4. Starts the services, waits until they are healthy and checks the web page.

When it is done, it opens the setup page at **http://localhost:18080**. On a machine without a graphical session, or with `--no-open`, it prints a private setup link instead. The link contains the setup code, so do not share it. Create your own account with a long passphrase. After the first administrator account exists, the initial setup is closed.

Data lives in `~/.local/share/lumen-server/instance` (more exactly `${XDG_DATA_HOME:-$HOME/.local/share}/lumen-server/instance`). It holds the keys in `.env`, the database in `db/`, uploads and app data in `app/`, device backups in `backups/` and the TLS data. On the first install the folder must be new or empty. `compose.yaml` and `images.env` in it belong to the installed version, so do not edit them. Put your own settings in `.env` and `compose.override.yaml`.

| Option | Meaning |
| --- | --- |
| `--directory PATH` | Use another data folder. |
| `--origin URL` | The web address of the server, saved at the first install. Further addresses can be added later under **Settings → Administration → Server addresses**. |
| `--bind IP` | The host address the web port listens on. The default is `127.0.0.1` for `localhost` addresses and `0.0.0.0` otherwise. |
| `--email ADDRESS` | For your own public domain: the e-mail address for a public HTTPS certificate. |
| `--name NAME` | The name of the installation (default `lumen-server`). |
| `--no-open` | Do not open a browser. |

#### Use it from other devices

With the one command the web address is the IP address of the server from the start (see above). When you build from source, `localhost` reaches only the server itself. For browsers and phones on other devices, give the web address on the first install, for example the IP address of the server:

```sh
./lumen install --build --directory /srv/lumen --origin https://192.168.1.20
```

Give the server a fixed IP address first. If it changes anyway, open Lumen at the new address and make it the main address under **Settings → Administration → Server addresses**. Without `--email`, Lumen issues the certificate itself with a local certificate authority. Your browser will warn until the device trusts it: **Set up this device**, linked on the setup and sign-in pages, downloads the certificate and shows the steps. If you need the file on the server itself, `./lumen certificate --directory /srv/lumen > lumen-server-ca.crt` writes it.

For your own domain, point DNS at the host and add `--email`. Lumen then gets a public certificate. The HTTPS port must be reachable. More on addresses, certificates and reverse proxies is in [`deploy/container/README.md`](deploy/container/README.md).

### Kubernetes

Every release brings a Helm package, `lumen-server-chart.tgz`, that starts the same checked images together with the update service. Use Helm 3 and a namespace of its own:

```sh
helm upgrade --install lumen ./lumen-server-chart.tgz --namespace lumen --create-namespace --wait --timeout 30m
```

Updates then take one click, and Lumen backs itself up every night once you add an S3 destination. You bring such a backup back on a fresh Docker host, not into a cluster. The [chart README](deploy/charts/lumen-server/README.md) has the setup, your own domain, the rights the update service gets in its namespace, and what has been tried: one node of k3s, no larger cluster.

To build the images yourself instead, use `./lumen install --build --kubernetes --context NAME`: it makes them available to the cluster (directly for a local Kind cluster, through a registry you give with `--registry` for any other) and installs the chart without the update service. See [`deploy/container/README.md`](deploy/container/README.md).

### After the installation

1. Open **Settings → AI & models** and set up a model provider. Lumen cannot answer without one. Provider access and costs are separate from Lumen, and the anonymous OpenCode starter access is switched off. Other HTTPS provider addresses must be allowed by the operator with `LUMEN_PROVIDER_ORIGINS`.
2. Invite other people. Each person has their own account.
3. Connect devices. For Lumen Desktop, open **Settings → Devices → Add device → Lumen Desktop**, enter a **Device name**, choose **Create connection request** and then **Open in Lumen Desktop**. Check server, account and rights in the desktop dialog and confirm. The link expires after five minutes. Lumen Mobile connects through the mobile sign-in of your server ([Mobile access](docs/mobile-access.md)). Connected devices, mobile ones included, are listed under Settings → Devices. A device gets only the rights you grant, and you can disconnect it ([Disconnecting devices](docs/device-disconnection.md)).
4. Back up the server (see below).

### Day to day

```sh
./lumen status
./lumen logs
./lumen stop
./lumen start
./lumen link
./lumen --help
```

A server installed with the one command lives in `/srv/lumen`: run `lumen` from there with `sudo`, for example `sudo /srv/lumen/lumen status`. For a source build, add `--directory PATH` if you chose another data folder. Starting and stopping never delete data and never build images.

A source build is updated by checking out the revision you want and running `./lumen install --build` again. This builds that revision and restarts your installation with its existing keys and data. The previous image references stay in `images.previous.env`. That is not a database backup and not an automatic rollback, so back up first.

A server installed with the one command updates from inside Lumen. The update service is switched on by the command and reads the signed channel [`release.json`](release.json) of this repository. Under **Settings → Administration → Server updates** you see what is new and choose **Install now** or **Later**. Lumen backs up data and keys first, and one update brings everything the new version changes, including the update service itself. New installations download a new version by themselves; installing waits for you unless you turn on **Automatic updates**. Returning to the previous version is only possible between versions with the same data format, and the release notes say when it is not. `./lumen updates` offers the same on the command line (`status`, `check`, `download`, `install`). A source build has no channel of its own: its operator provides one with `./lumen updates configure --channel … --registry … --public-key …`. See [Server updates](docs/server-updates.md).

#### Coming from 2026.12.1

Press **Install now** as usual, then run the install command once more on the server:

```sh
wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash
```

It keeps your data, keys and address and renews the update service. After that, updating takes one click. If you installed into your own folder, add `-s -- --directory /your/folder` after `bash`.

#### After a power cut

If Lumen does not come back after a power cut, or updates keep failing afterwards, run the install command again on the server. It finishes or undoes the interrupted update, and your data is kept.

### Back up the server

On an installation with the update service (the one command switches it on), **Settings → Administration → Server backup** backs up the whole server every night to an S3 storage outside the server, encrypted and while Lumen stays open. Download the recovery sheet or print it and keep it away from the server: with it, an empty installation brings the server back in the browser. Files in external folders and buckets come along only for a destination with **Include files from storage locations** switched on: it is ticked when you add or connect a destination and off for the ones you already have. The destination needs room for them, and files you delete later are not removed from it yet. See [Server recovery](docs/server-recovery.md).

The Helm package of a release backs up in the same way, and its backup comes back on a fresh Docker host. Installations without the update service, such as source builds, have no server backup: back up the keys, the app data and a consistent database state yourself, encrypted (see [`deploy/container/README.md`](deploy/container/README.md)). The device backups in the Backups app do not replace this. The former tool `deploy/recovery.py` is no longer part of the repository; to restore a backup made with it, use the program of the version that made it.

## Security and privacy

- **Accounts**: every person has their own account, by invitation, with a passphrase, optional TOTP and recovery codes. Session cookies are HttpOnly and Secure, and login attempts are rate limited.
- **Rights**: PostgreSQL row-level security decides who may read which resource. Runs of Lumen check your rights, your devices' rights and the selected sources again. Projects do not widen access.
- **Confirmations**: Lumen only drafts mail, edits to existing notes and entries in its memory. They take effect after your yes. It changes appointments at once only in a conversation you are watching in which it has read no appointments and nothing from others; otherwise, and whenever a change moves a meeting in a chat, it asks first. This does not cover a website you sign in to yourself in a browser Lumen opens for a task: once you hand it over, Lumen can do there what you can, and that it sends, buys, changes or deletes only what the task asks for is an instruction to the model, not a lock.
- **Sandbox**: the engine starts with all tools denied. Lumen's tools check typed arguments and your current permissions. Engine and code processes run in a Landlock and seccomp sandbox. If the sandbox is not available, they do not start.
- **What stays where**: your data stays on your server. Text you use in an AI task goes to the model provider you set up. Speech recognition, OCR, meaning search and photo analysis run on the server once their models are installed.
- **Encryption**: HTTPS protects the connection. Vault entries and device backups have their own encryption, and the keys stay with you. Notes, conversations and projects are not end-to-end encrypted, so the server administrator is inside the trust boundary. Provider keys are encrypted at rest with a key the server owns.
- **Docker access**: only the optional update service gets the Docker socket.

No external security audit is claimed. See [`SECURITY.md`](SECURITY.md) for the boundaries and the open limits.

To report a vulnerability, use the private way on GitHub: open the Security tab of this repository and choose "Report a vulnerability". Please do not open a public issue for it.

## License

Lumen Server is licensed under [AGPL-3.0-only](LICENSE). [`LICENSE-PLAN.md`](LICENSE-PLAN.md) describes the scope of the grant. Third-party components keep their own licenses. They are listed in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), and their license texts are in [`licenses/`](licenses).

A running server shows its license and where its source code is: under **Settings → About**, on the sign-in page and at `/notices/SOURCE.txt`, which is the file [`licenses/SOURCE.txt`](licenses/SOURCE.txt) (AGPL section 13). If you run a modified version, offer its source code in the same way. The `Source:` line in that file is where the address goes.

## Contributing

Bug reports are welcome as issues. Pull requests are welcome after you have accepted the [Contributor Agreement](CONTRIBUTOR-AGREEMENT.md). [`CONTRIBUTING.md`](CONTRIBUTING.md) explains how.

## Known limits

- The one-command installer is made for Ubuntu 26.04 LTS and Debian 13 and installs Docker only through `apt`. On another system, install Docker and Docker Compose first, or build from source.
- One host with Docker Compose is the main way to run it. The Helm package for Kubernetes has been tried on a single node only, and nothing can be restored into a cluster.
- Linux x86_64 only, with kernel 6.12 or newer. ARM and rootless Docker are not supported.
- The address of the first install stays the installation address. Further addresses can be added; Lumen Desktop and Lumen Mobile remember one of them.
- Lumen needs a model provider that you set up. Answers can be wrong, so check important results and actions.
- There is no sign-in with passkeys (they unlock the Vault only) and no single sign-on, and no account e-mail delivery. A password reset needs a recovery code you saved earlier, or a one-time link that the administration creates.
- The bundled meeting service comes with the update service, which the one command installs. Kubernetes and source builds without it need your own LiveKit server.
- The Google connections through your own access are tested against a stand-in for Google, not yet against a real Google account.
- Server backup needs the update service and an S3 storage. Over HTTPS the server must trust its certificate; self-signed ones are not accepted. Source builds without the service have no ready-made server backup.
- Lumen Server is self-hosted software for an operator and the people they invite. It is not a public multi-tenant service, its sandbox does not qualify mutually hostile tenants, and it has not had an external security audit.

## More documentation

- [Documentation index](docs/README.md)
- [Capabilities and limits](CAPABILITIES.md)
- [Install and operate](deploy/container/README.md)
- [Running from a development checkout](deploy/README.md)
- [Security](SECURITY.md)
- Open-source credits: [CREDITS.md](CREDITS.md) thanks the most important projects Lumen Server builds on; the complete inventory with versions and license texts is in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
