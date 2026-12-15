# Lumen Code: development and external execution

OpenCode runs as its own process inside the fixed Lumen Code service, restricted by
Landlock and seccomp. Project files, conversation profiles and saved versions stay
in the existing Code data storage. A Code project does not start any Docker
containers or Kubernetes pods; the service needs neither the Docker socket nor
Kubernetes admin permissions. Linux with Landlock ABI6+ and libseccomp is required.
If the isolation is missing, the start fails closed.

Each conversation gets its own profile. Only the current working copy and its own
profile are reachable; other profiles, runtime keys, server data and process
environments stay blocked. Project files are read-only in plan mode.
Metadata changes are blocked, because processes no longer have their own mount
namespace boundary. The native process receives only the selected model/MCP
connection and, if set up, the private SSH command broker. No server environment
and no open controller file descriptors are passed on.

Without an execution target you can use the file tools, Code chat, Git review and
project export. Shell commands, tests and builds are not run. The interface and
the model context state this limit explicitly. There is no automatically chosen
local target and no fallback run. Old local target markers only mean
“not set up”; existing project files and conversation profiles stay
unchanged. No data migration.

Static HTML/JavaScript apps are read directly as files through the existing
isolated desktop preview area, without a start command or build target. A
CSP sandbox blocks server access, forms and external network connections. Apps with
their own server use the chosen SSH target and a private SSH tunnel.
The browser preview opens on a separate HTTPS address (setup below).

Process output of external jobs is stored under jobs/build or jobs/plan, separate from
project files and conversation profiles. LUMEN_CODE_LOG_BYTES (default16MiB) and
LUMEN_CODE_LOG_RETENTION_DAYS (defaultsevendays) limit how much output is kept.
Archiving/revoking stops the related processes. A service restart does not start
old commands again. The operator sizes the fixed Code service to fit the number of
engines open at the same time; there are no dynamic project containers.

## Lumen's own computer

Next to the projects, the Code service provides a shell to every task on
`127.0.0.1:8034` (runtime key) (`rust/src/own_computer.rs`). Folder:
`LUMEN_CODE_ROOT/.computer/<Person>/<Gespräch>/` (person, conversation) with `box/` (working folder, HOME, TMPDIR;
files and anything installed with pip or npm stay there) and `jobs/` (output and
exit codes, out of reach for commands). Commands run in `bash` (with its own `~/.profile`) in the same
Landlock/seccomp sandbox as the Code engine: only `box/` is writable (additionally readable: `/etc/passwd`, `group`, `debian_version`, `services`, `protocols`, `mime.types`, `/dev/zero`), the network is limited to HTTPS, DNS
and the conversation's own port. Unlike the engine, the computer may change file permissions, owners,
timestamps and extended attributes (git, pip, tar); Landlock does not mediate these
calls, so they work on every file whose path a command knows, without being able to read or
write it. Runs without a viewer that have read both private and foreign content
start commands without network. A command runs until it ends, the person cancels the task,
`lumen_computer_stop` stops it or the service restarts; a restart does not start anything
again. The folder is on the same disk as the Lumen data and remains after a
conversation is deleted. The memory limit of the service is 2 GB in the Compose files.

### Browser

The computer's image carries Debian's `chromium-headless-shell` (no window). `chromium` there is
`lumen-backend` under another name (`own_computer::browser`) and starts it with `--no-sandbox
--no-zygote --in-process-gpu --disable-dev-shm-usage`: an ordinary program in Lumen's computer, not a
tool and not a kind of run, with the same folder and network limits as every command. Only this
computer may additionally use connected SEQPACKET socket pairs for it (`packet_pairs` in `isolate`);
the Code engine and the other helpers may not, and the browser does not start there.

`--dump-dom`, `--screenshot` and `--print-to-pdf` handle a page in one command. For clicking and typing
it runs in the background with `--remote-debugging-port=$PORT` and is driven over DevTools (Node has
`WebSocket` built in); whoever wants Playwright installs `playwright-core` into the folder and names
`/usr/local/bin/chromium` as `executablePath`. It is not shipped.

The end of a task leaves background programs running. That is why every browser started this way ends
by itself after one hour (`LUMEN_BROWSER_SECONDS` in the command sets another time);
`lumen_computer_stop`, a cancel by the person and a restart end it earlier.

Limits:

- The browser's own sandbox is off: a flaw in it would give a foreign page the rights of this computer
  (the conversation's folder including cookies in it, HTTPS and DNS to anywhere).
- Like `curl`, it also reaches web interfaces in the home network or cluster on port 443, there with
  clicking, typing and page JavaScript.
- On kernels below Landlock ABI 10, UDP is not restricted; pages could use WebRTC or QUIC there.
- All conversations share the service's memory; a browser with one page needs about 180 MB, with a heavy
  page over 600 MB.

### Moving files

`lumen_files_transfer` (`rust/src/file_transfer.rs`) takes a byte-for-byte copy of a file from
Drive, from a mail attachment or from a computer to Drive or to a computer, at most
256 MiB per call, and never replaces an existing file. For this, both computers answer
the same two requests in chunks of at most 512 KiB (`rust/src/computer_files.rs`):

- `take` with `job`, `path`, `offset`: response `name`, `size`, `data` (Base64).
- `put` with `job`, `path`, `name`, `offset`, `data`, `size`, `sha256`: response `written`, and for the last
  chunk, after the checksum has been verified, `done` and `path`. The chunks are collected in `.lumen-<job>.part` next to the
  destination. If `path` names a folder, the file keeps `name`. If exactly this file is already there, the
  response is `done`; a different one is left untouched.

Lumen's computer only accepts paths inside the conversation's folder and follows no links. The person's computer
needs a Lumen Desktop version that knows `take` and `put`; an older one refuses without
running anything. What moves from the person's own computer to Drive counts there as theirs (like the
output of their computer); what comes from a mail attachment or from Lumen's computer does not. The tool writes
to Drive without asking for a yes in a conversation the person is watching, and in their own routines and wake-ups
([New items in Drive](../docs/acts.md#neues-in-drive)).

### On the person's computer

With `computer` (the ID of a desktop from `lumen_devices_list`), the same three tools reach
the person's session on that computer, without a sandbox. The Code service is not involved: the API
puts the command into the existing long poll of the paired desktop (`rust/src/mcp_desktop.rs`,
`/bridge/programs/poll` and `/reply`; only in the memory of the one API process, never repeated). The
desktop only accepts it while “Lumen may use this computer” is switched on there, and runs every
command in its own systemd user unit (Lumen Desktop, `native/service/README.md`).
If there is no response, the outcome is unclear, never a success. If the person cancels the task, the
server tells the desktop which commands to stop; if the computer cannot be reached at that moment, this takes
effect at the next poll. `lumen_devices_list` says for each of the person's own desktops whether it is currently there
(`reachable`) and may be used (`lumen_may_use`). If it was not there, or if a command runs
longer than the run, a wake-up waits for it (`lumen_wake` with `computer.back` or `command.done`,
[Code & Automation](../docs/code-automation.md#von-lumen-gesetzte-wecken-01122026)).

**Who:** the person's own conversation that they are watching (from another device with the “Control devices”
permission), and their own routines and wake-ups. Not: subtasks, shared conversations, members,
Code automations, and no run without a viewer in a conversation in which a program
has started a turn in their name (it can make Lumen set a wake-up there). Anything that was asked on the desktop
while its confirmation had expired blocks this too, but only until the person confirms the
device again ([Confirmation](../docs/acts.md)).

**Without a viewer, after foreign content**, the first `lumen_computer_run` or `lumen_files_transfer` there asks the
person (`tool_approval`):
the call is not executed, the run waits for up to 7 days, and after their yes the model calls
again. The yes applies to all further commands and file transfers of this run; the next execution asks again. After
a rejection or expiry, nothing starts in this run and the person is not asked again. Checking on and
stopping commands never ask. “Foreign” is narrower here than for outflow
(`outflow::foreign_here`, target picture decision 58: mail, web, service responses, things shared by others);
web and changes in Lumen keep `outflow::foreign`. The contract states this for each tool:

- `reads_foreign` counts, unless a rule exempts the individual call.
- `own_if: "computer"`: the output of the person's own computer (`computer` set) does not count; the output of
  Lumen's server computer does.
- `own_if: "store"`: when reading, the server checks whether everything shown is definitely theirs, and notes this
  on the receipt (`own:read`): their own storage without other members, written by them; nothing taken over from the
  Inbox (note, project task, link, saved attachment: recognised by the handover receipt
  or by the link back to the Inbox); no copied or transferred files; other runs only if they
  have not read anything foreign themselves. Without this note the call is foreign, also for tools without
  `reads_foreign` that can show other people's text (project, memory, household, a home step
  with `lumen_act`).

Foreign without any tool: runs of the Infrastructure app, attachments, a handed-over mail or notification, the
text of an external event (also after quiet time), an adopted repetition, responses of
remote services; included notes and memories as soon as one of them is not theirs. Receipts
from before this version carry no note and count as foreign.

Not detectable and therefore counted as theirs: text from the web or mail that they typed or
pasted themselves, and what Lumen wrote itself (`lumen_notes_create`, `lumen_act` “note”,
memory, project task), even if the writing run had read mail or web; the names of
a project's linked conversations; and files on their computer.

## Building the Code service from source

In the repository root on a Linux x64 computer:

```sh
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
```

The build uses public Node/Python images pinned by digest and
the same verified OpenCode build as the API image. The plugin dependencies
are installed from the existing lock file. An internal Lumen registry,
a prebuilt API image and registry credentials are not needed for this.
The Linux isolation is only needed when the engine starts; a successful
image build alone does not confirm it yet.

## External builds and tests over SSH

A Code project can choose an approved SSH target under **Build & Test**.
Normal OpenCode shell commands and the process view use the same target.
The setup view checks an already approved target over real SSH: system,
shell, owner/permissions of the build directory, free disk space and available tools.
The check writes no project files and only changes the chosen target after you click
“Use this target for the project”. A successful test is a snapshot;
current access and the host key are checked again on every further connection.
The restricted OpenCode engine stays on Lumen Server. Planning reads the local project copy;
remote shell commands are blocked in plan mode. A target that is unreachable or
revoked produces an error, not a local fallback run.

The operator sets up a separate unprivileged SSH build user for each
Lumen user. This user must only be able to reach the build environment
meant for it: project commands have its full permissions. Do not store private
files, server administration keys or production credentials there.
The dedicated build disk needs suitable storage and process limits.
The target needs Linux on x86_64 or ARM64 (aarch64), OpenSSH, `/bin/sh` with
the usual tools (`uname`, `ls`, `sha256sum`) and, for Git actions, `git`;
no Python, no Docker runtime, no Lumen service and no installation
with administrator rights. On the first command, Lumen transfers its static helper program
`lumen-code-agent` to `<Buildordner>/.lumen-code-agent/` (build directory), named
after its SHA-256, and only starts it if this checksum matches before every start.
Other systems or architectures are rejected with a message. When uploading
a new version, Lumen removes copies there that are older than one week.

In the **Code service**, and only there, set `LUMEN_CODE_SSH_TARGETS` to a private
JSON file. Mount keys and SSH configuration read-only outside of
`/code-projects`, for example as a Kubernetes Secret with file mode 0400 and
a matching `runAsUser`/`fsGroup`. Never copy them into a project, image or
repository. No password for the SSH connection is stored in the model or the
browser. Existing operator configurations remain readable. New targets can also be set up
under Settings → Administration → Build computers (see below).

Example **without real credentials**:

```json
{
  "linux-builder": {
    "title": "Mein Linux-Buildrechner",
    "owners": ["00000000-0000-0000-0000-000000000001"],
    "host": "lumen-builder",
    "config": "/code-ssh/config",
    "root": "/srv/lumen-builds"
  }
}
```

`owners` contains exactly one Lumen user. Several users get separate
SSH accounts/target definitions. `host` is an alias in the OpenSSH configuration
managed by the operator, not a host freely chosen by the model. Example configuration:

```sshconfig
Host lumen-builder
    HostName build.example.invalid
    User lumen-build
    IdentityFile /code-ssh/identity
    IdentitiesOnly yes
    UserKnownHostsFile /code-ssh/known_hosts
```

Verify the real host key outside of this connection and put it into
`known_hosts`. StrictHostKeyChecking, BatchMode and disabled
agent forwarding are enforced. The specified remote folder must already
exist, belong to the build user and have mode 0700.

Every command gets a new private copy of the current project files. Output
is streamed back; the exit code and the resulting file hashes are checked. New
files, binary files and deletions come back. Local changes made in parallel
are kept; conflicting files are placed under `.lumen-results/<id>/`
for review. Conflicts return code 124, transfer/SSH errors code 125,
cancellation code 130. Other exit codes come from the actual project command.
After the job, its temporary files are removed. A cancellation or a dropped SSH
connection ends the remote process group; daemon processes that deliberately broke
out of the group are the job of the operator's restricted build environment.

Each transfer is limited to 512 MiB of regular file bytes and 100,000 archive entries;
exceeding these aborts with an explicit error. Temporary transfer files are stored
in the Code data storage or the remote build folder, not on the system disk.
There is no incremental package cache yet. A running HTTP app server
binds to `127.0.0.1:$PORT`; only the explicitly assigned project ports are
forwarded over SSH to the private preview. The SSH user needs TCP forwarding.
Do not use any additional `LocalForward`/`RemoteForward` entries in this dedicated SSH configuration.
Saved apps do not automatically change their execution target because of this.

An arbitrary MCP is not an execution target yet. It has to offer verifiable
file transfer, process start/cancel, output and exit codes. The
SSH path does not claim general MCP compatibility.


## MCP programs on the SSH target

A target definition may also contain an `mcp` catalogue, for example:

```json
"mcp": {
  "project-tools": {
    "title": "Meine Projektwerkzeuge",
    "command": ["/opt/mcp/bin/project-tools", "--stdio"]
  }
}
```

This is an excerpt from inside the target definition. Do not write credentials into
the arguments. The programs are on the build machine and use their protected
configuration there. The user selects them one by one under **Build & Test**
for this Code project. Choosing a machine does not enable any programs.

In Build mode, OpenCode gets the normal MCP tools, resources and prompts.
The SSH processes only run on the selected target, never on the API/worker. Their
lifetime is tied to the current task; lost worker connections
are closed after at most 120 seconds without a sign of life. Revoking or
changing the target ends existing connections. MCP sampling, elicitation and
subscriptions are not enabled in this bridge; they are not faked.

## Private browser preview

The server administrator sets `LUMEN_CODE_PREVIEW_ORIGIN=https://preview.example.invalid`
on the API/worker. For `*.preview.example.invalid` you need DNS, a valid TLS certificate
and a reverse proxy that forwards only to the native Lumen backend (`lumen-proxy-api:8090`);
it passes the `Host` and WebSocket upgrades through unchanged.
This address must not be the sign-in address. It is not forwarded to the Lumen web
page. Ideally the preview uses its own registered domain.

Every opened preview window gets its own random host name. This way
two projects share neither an origin nor cookies. A one-time start link is valid for 60
seconds; the HttpOnly/Secure host cookie access that follows is valid for at most 15 minutes.
Every request also checks the original Lumen session, the account and the
current project/device permissions. Signing out, archiving or removing permissions ends
access. Lumen cookies, runtime access and SSH keys are not passed to the app.

**Static files** opens `index.html` and relative assets from the review snapshot.
**Running app server** forwards HTTP and WebSockets through the same private tunnel
to the main port (`$PORT`) of the chosen SSH target. Run the start command beforehand in the Code chat
or terminal. This way live updates, for example with Vite, work too.
The reverse proxy must forward WebSocket upgrades to the API unchanged.
WebSockets need their own preview origin and the same cookie access;
they check permissions on every message and once per second while idle. Text, binary data
and negotiated subprotocols are preserved. Each API process allows at most
32 connections and messages up to 1 MiB; queues are limited.
External CDN resources stay blocked by the preview CSP.
Without this operator setup, the interface shows the missing requirement;
it does not use an insecure fallback on the Lumen sign-in address.


## Existing publications

Static published apps no longer start a helper web server. For old
publications, only the default command that used to be saved automatically
is read as a static preview. This is a limited reader for
existing entries; records and file versions are not migrated or
overwritten. Other explicitly saved start commands still need
a chosen SSH target. The old native WebSocket proxy, which can no longer run in the
fixed runtime, has been removed. The new private browser transport uses
the current preview access; direct static previews do not open WebSockets.

### Incremental SSH transfer

Each user/project/target combination gets its own marked private `lumen-project-<hash>` copy under the approved build directory. Content manifests are compared before execution and before results are returned; unchanged bytes are not transferred again. This also keeps existing dependency files. A lockfile change is transferred as a content change; the project or OpenCode still chooses the required install commands, and they are never claimed to be done because of a cache. The limits remain 512 MiB/100,000 files per project transfer. Only marked, inactive caches of your own are cleaned up after seven days or when there are more than 32 copies. There is no access to other cache directories and no container management.


## Protected first-time registration in the interface

Under **Settings → Administration → Build computers**, a full
server administration session can prepare a new machine, check it, approve it for exactly one
active Lumen account and revoke it. Device/app sessions and normal
accounts do not get these permissions. No data migration is required.

The operator enters the host, port, unprivileged SSH account, private build directory
and an independently verified public host key. Lumen generates
its own Ed25519 access key. Only its public part is shown, so that it can be
installed in `authorized_keys`. The configuration is stored under
`LUMEN_CODE_ROOT/.ssh-targets`, mode0700/0600; private keys are encrypted with
authentication, using a key derived from the private runtime
capability. The runtime capability and the encrypted configuration belong to the
protected set of data needed for recovery. Rotating the capability has to take these
keys into account; they cannot be read without their previous key.

The SSH credentials of the
[Infrastructure](../docs/infrastructure.md) app (`infra-…`) are stored in the same directory with the same key protection. They are not build machines: a
Code project cannot choose them as an execution target, and each call over them runs only a
single read command that has been checked by the API process.

SSH receives keys, known hosts and configuration through sealed anonymous
Linux RAM files. No private keys in project files, environment variables,
API responses or temporary files on disk. The existing Landlock/seccomp
process protection blocks project processes from accessing controller files and FDs.
Every approval checks the pinned host key, the account and the
build directory again; root accounts are rejected. No unknown host is accepted
automatically. A change of host requires a new registration.

Revoking removes the configuration and stops related running projects.
The operator then also removes the public access key on the
build machine; revoking the local approval does not remotely delete it from `authorized_keys`.
