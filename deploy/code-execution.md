# Lumen Code: development and execution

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

Commands run without any further setup on **Lumen's computer**, directly in the project folder:
`lumen_computer_run` in the Code conversation, terminal, Git, app start, preview and parallel
branches. It is the sandbox of Lumen's computer (below); only the working copy
`working/` and the folder `home/` next to it are writable (HOME, TMPDIR, anything installed with pip or npm);
the network is limited to HTTPS, DNS and the ports of the project (additional connection ports have no effect
here). A command belongs to the project and runs until it ends, somebody stops it, the
person cancels the task or the service restarts. If a project chooses an SSH target under
**Build & Test**, the commands run there, through `lumen_computer_run` as well; the engine has no shell of
its own. The project folder belongs to the private context. As soon as the run
has read foreign content, every further command on Lumen's computer starts without network.
On an SSH target, calls of the MCP programs approved there are then rejected too.
Saved settings stay: “no target” means Lumen's computer. No data migration.

Static HTML/JavaScript apps are read directly as files through the existing
isolated desktop preview area, without a start command or build target. A
CSP sandbox blocks server access, forms and external network connections. Apps with
their own server listen on `$PORT`; if it runs on an SSH target, a private SSH tunnel leads there.
The browser preview opens on a separate HTTPS address (setup below).

Process output of the project commands is stored under jobs/build or jobs/plan, separate from
project files and conversation profiles. LUMEN_CODE_LOG_BYTES (default 16 MiB) and
LUMEN_CODE_LOG_RETENTION_DAYS (default seven days) limit how much output is kept.
Archiving/revoking stops the related processes. A service restart does not start
old commands again. The operator sizes the fixed Code service to fit the number of
engines open at the same time; there are no dynamic project containers.

## Lumen's own computer

Next to the projects, the Code service provides a shell to every task on
`127.0.0.1:8034` (runtime key) (`rust/src/own_computer.rs`). In a Code conversation its folder is the
project folder (above); otherwise:
`LUMEN_CODE_ROOT/.computer/<person>/<conversation>/` with `box/` (working folder, HOME, TMPDIR;
files and anything installed with pip or npm stay there) and `jobs/` (output and
exit codes, out of reach for commands). Beside them, every person has `.computer/<person>/keep/`,
their folder that stays. In the HOME of every command, also in a Code conversation, the link
`~/.lumen-keep` points there: all their conversations, routines and wake-ups see and write it, scripts
and anything installed there (`python3 -m venv ~/.lumen-keep/venv`,
`npm install --prefix ~/.lumen-keep`) are still there next time, and the tool description tells the
model to look there first. Commands of other persons are not granted it; an SSH target and the
person's own computer do not have it. The link is deliberately not a variable: a variable that is
unset there would turn `"$X"/*` into `/*`, a missing link only into a path that does not exist. It is
hidden so that `~/*` does not name it; if it is removed, the content stays and the next command puts
it back. Programs that record their path at install time (the scripts of a venv, for example) record
the way through this conversation's link. Runs at the same time share the folder without a lock, like
two shells in one folder.

**Subtasks** use the same commands and therefore the browser, in the folder of the conversation of the run
that handed them the work: files are there for both without a copy, and the subtask names the paths in its
answer. The port belongs to the own conversation instead, or two subtasks with
`--remote-debugging-port=$PORT` would drive one browser: every subtask has its own `$PORT`, and
`$RUN_PORT` is the one of the main run. What a subtask serves on its own port the others do not reach. The
network rule holds for the whole family, and a subtask is never watched. When the person cancels the main
task, the commands of all its subtasks end too; when it ends otherwise, those of the subtasks it leaves
open.

Commands run in `bash` (with its own `~/.profile`) in the same
Landlock/seccomp sandbox as the Code engine: only `box/` and `keep/` are writable (additionally readable: `/etc/passwd`, `group`, `debian_version`, `services`, `protocols`, `mime.types`, `/etc/fonts`, `/dev/zero`), the network is limited to HTTPS, DNS
and the ports just named. A command can read and set resource limits (`prlimit`) only for
itself. Unlike the engine, the computer may change file permissions, owners,
timestamps and extended attributes (git, pip, tar); Landlock does not mediate these
calls, so they work on every file whose path a command knows, without being able to read or
write it. So that a command cannot shut anybody out this way, the service gives itself back the
rights to its own folders before each use and at startup (code root, `.controller.lock`, `.computer`,
`.ssh-targets` with the build machine files, the folders of person and conversation, the project
folder with its entries) and removes a default ACL there. A command that repeats this all the time
disturbs everybody until its task is cancelled, it is stopped with `lumen_computer_stop` or the
service restarts; other persons cannot end it. Runs without a viewer that have read both private and
foreign content start commands without network. A command runs until it ends, the person cancels the task,
`lumen_computer_stop` stops it or the service restarts; a restart does not start anything
again. Every command runs below a process of its own that keeps everything it starts: ending it also
reaches detached programs (new session, empty environment), also in a Code conversation and when the
command keeps the way to the project shut. Stopping and shutting down answer in a fixed time; if
something still runs then, `lumen_computer_stop` does not report it as stopped but names it, and the
ending goes on. The command counts as done as soon as its shell ends, and what the shell leaves in
the background keeps running; in a Code conversation, however, the exit code stays empty until
nothing runs any more. Both folders are on the same disk as the Lumen data, without a size limit of their own, and
remain when a conversation is deleted or an account deactivated (an account is not deleted). A full
backup of the volume contains them, a database-only backup does not. The memory limit of the
service is 2 GB in the Compose files.

On origin the same holds as for Drive: a file in the folder that stays carries none; what a command
prints always counts as foreign. A script left there may come from a run that had read foreign
content, and the first command of a later unattended run still runs it with network.
On private content the folder is wider than Drive: what a command reads there does not count as
private, even if an earlier run left private content there; read from Drive it would.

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
  (the conversation's folder and the folder that stays, including cookies in them, HTTPS and DNS to anywhere).
- Like `curl`, it also reaches web interfaces in the home network or cluster on port 443, there with
  clicking, typing and page JavaScript.
- On kernels below Landlock ABI 10, UDP is not restricted; pages could use WebRTC or QUIC there.
- All conversations share the service's memory; a browser with one page needs about 180 MB, with a heavy
  page over 600 MB.
- Nothing but this memory limits how many commands run at once: the worker's places count runs, not their
  programs.

### A browser she operates herself

`lumen_computer_hand_over {url, reason}` is for the step only the person can do: a sign-in, a challenge, a second
factor. The run waits with a card. There she opens a browser inside Lumen (in her web browser, also on a phone; not in a
paired program), sees a picture of the page and taps, types and scrolls in it herself. After "Done" the run goes on,
calls the tool again and gets the port of that browser: `$BROWSER_PORT` in commands started from then on, never in a
subtask's, to drive it over DevTools as above. Before she is asked again about the same browser, the service takes the
port back and ends the commands that had it; browser, page and sign-in stay, and the port comes back with her next
"Done". Where such a command cannot be ended for certain, the browser ends instead. What it downloads lands in `Downloads/` of the conversation's folder at once, also while
she still operates it; a run can read it there before "Done". A file appears under its name once it is complete; one whose
name is there already gets a number (`rechnung (2).pdf`), nothing is replaced.

- Only in her own conversation while she watches: not in a subtask, routine, wake, shared conversation or Code project.
  Only `https`.
- The service of Lumen's computer starts the browser itself behind the boundary of `isolate`, without a shell or
  `~/.profile` of hers, with a temporary HOME that goes with it. While a card waits for her no command can connect to it.
  What she types is kept nowhere: no receipt, log or error text holds it.
- It ends with its run, with "Not now", with a cancel, a restart of the service and after an hour
  (`LUMEN_BROWSER_SECONDS` of the service), and the sign-in with it. A follow-up asks her again.
- One browser per task. Asked again in the same run for another address, a new page opens in it. A script that an
  earlier command put into a page itself stays with that page.
- After "Done" Lumen can do there what she can. That it sends, buys, changes or deletes only what the task asks for is
  an instruction to the model, not a lock.
- `url` may come from a mail or a search result, so a phishing mail can bring a fake sign-in page there, and no password
  manager warns her by not filling it in. The card and the view name the host.
- A site that turns the headless browser away cannot be used this way; nothing disguises it. With a connected computer
  that has a browser program, the run can work there.
- Select lists are drawn in the page, so a tap chooses an entry. A list in a frame of another site, or inside a page's
  own component (shadow root), stays the browser's own: there a tap does not choose; type its first letters and press
  Enter, or use the arrow keys of a keyboard.
- The memory of such a browser counts into the service's (`LUMEN_CODE_MEMORY`): about 200 MiB with a simple page,
  more with a heavy one (the limits above); real sign-in pages were not measured.

### Looking at pictures

`lumen_files_read` with `path` instead of `id` shows the model a PNG or JPG picture from Lumen's
computer: from the conversation's folder, in a Code conversation from the project folder, or from
`~/.lumen-keep/…`. It is the same picture view as for a Drive file (at most 512 MiB, made at most 1600
pixels for the model), with the rights of the computer: not in conversations others read, and not
while planning in a project. PDF pages and the person's own computer are not part of it, and
`lumen_files_describe` (for models without picture input) takes no path. The picture counts like the
output of a command: as foreign content, not as private. Looking alone does not take the network from a
run without a viewer. If the run has also read something private of the person, it works without
network as ever.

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

Lumen's computer only accepts paths inside the conversation's folder and the folder that stays
(`~/.lumen-keep/…`) and follows no links. The person's computer
needs a Lumen Desktop version that knows `take` and `put`; an older one refuses without
running anything. What moves from the person's own computer to Drive counts there as theirs (like the
output of their computer); what comes from a mail attachment or from Lumen's computer does not. The tool writes
to Drive without asking in a conversation the person is watching, and in their own routines and wake-ups
([New items in Drive](../docs/acts.md#new-items-in-drive)).

`lumen_drive_update` (same file) saves a file from Lumen's own computer as the new version of the Drive file
the run read: the same name and folder, the version before stays. It takes the file's id and revision, the path
on Lumen's computer, its SHA-256 sum and one sentence on what is different. It is a change (`effect: changes`),
so it waits like every change; a file changed since, or other bytes than the named sum, are refused before the
person is asked and again when she allows. A file of the person's own computer comes over with
`lumen_files_transfer` first.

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
[Code & Automation](../docs/code-automation.md#wake-ups-set-by-lumen-2026-12-01)).

**Who:** the person's own conversation that they are watching (from another device with the “Control devices”
permission), and their own routines and wake-ups. Not: subtasks, shared conversations, members,
Code automations, and no run without a viewer in a conversation in which a program
has started a turn in their name (it can make Lumen set a wake-up there). Anything that was asked on the desktop
while its confirmation had expired blocks this too, but only until the person confirms the
device again ([Confirmation](../docs/acts.md)).

**Without a viewer, after foreign content**, the first `lumen_computer_run` or `lumen_files_transfer` there asks the
person (`tool_approval`):
the call is not executed, the run waits for up to 7 days, and after their permission the model calls
again. The permission applies to all further commands and file transfers of this run; the next execution asks again. After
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
  have not read anything foreign themselves; the task text of a routine only where it is theirs alone and carries no
  mark of foreign content (`after_foreign`). Without this note the call is foreign, also for tools without
  `reads_foreign` that can show other people's text (project, memory, household, the answer of the house).

Without any tool, these count: foreign or unclear content of an Infrastructure task, attachments, a handed-over mail or notification, the
text of an external event (also after quiet time), an adopted repetition, responses of
remote services; included notes and memory entries as soon as one of them is not theirs. Receipts
from before this version carry no note and count as foreign.

Not detectable and therefore counted as theirs: text from the web or mail that they typed or
pasted themselves, and what Lumen wrote itself (`lumen_notes_create`,
memory, project task), even if the writing run had read mail or web; the names of
a project's linked conversations; and files on their computer.

## Building the Code service from source

In the repository root on a Linux x64 computer:

```sh
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
```

The build uses public Node/Python images pinned by digest and
the same verified OpenCode build as the API image (published images of both come without it; the running server
downloads it from its makers). The plugin dependencies
are installed from the existing lock file. An internal Lumen registry,
a prebuilt API image and registry credentials are not needed for this.
The Linux isolation is only needed when the engine starts; a successful
image build alone does not confirm it yet.

## External builds and tests over SSH

A Code project can choose an approved SSH target under **Build & Test**.
The model's commands (`lumen_computer_run`) and the process view use the same target.
The setup view checks an already approved target over real SSH: system,
shell, owner/permissions of the build directory, free disk space and available tools.
The check writes no project files and only changes the chosen target after you click
“Use this target for the project”. A successful test is a snapshot;
current access and the host key are checked again on every further connection.
The restricted OpenCode engine stays on Lumen Server. Planning reads the local project copy;
remote shell commands are blocked in plan mode. A target that is unreachable or
revoked produces an error; Lumen does not switch computers by itself.

The operator sets up a separate unprivileged SSH build user for each
Lumen user. This user must only be able to reach the build environment
meant for it: project commands have its full permissions. Do not store private
files, server administration keys or production credentials there.
The dedicated build disk needs suitable storage and process limits.
The target needs Linux on x86_64 or ARM64 (aarch64), OpenSSH, `/bin/sh` with
the usual tools (`uname`, `ls`, `sha256sum`) and, for Git actions, `git`;
no Python, no Docker runtime, no Lumen service and no installation
with administrator rights. On the first command, Lumen transfers its static helper program
`lumen-code-agent` to `<build directory>/.lumen-code-agent/`, named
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
    "title": "My Linux build computer",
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
    "title": "My project tools",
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

**Static pages need no setup.** Without a preview address `index.html` and its relative
assets open inside Lumen, in a frame the server itself sandboxes: no sign-in cookies, no
browser storage, and no pages, files or requests from elsewhere. Browsers offer no way to block WebRTC, so open only
apps you trust. Use relative paths (`assets/…`, not `/assets/…`).

**An app with a server of its own** needs a preview address. The server administrator sets
`LUMEN_CODE_PREVIEW_ORIGIN=https://preview.example.invalid` on the API/worker. For
`*.preview.example.invalid` you need DNS, a valid TLS certificate and a reverse proxy that
forwards only to the native Lumen backend (`lumen-proxy-api:8090`); it passes the `Host`
and WebSocket upgrades through unchanged. With Docker Compose the line goes into the
installation's `.env` (then `lumen start`): the web server of the installation takes these
names itself, with Lumen's own certificate; a public wildcard certificate needs DNS
validation in a reverse proxy of your own.

This address must not be the sign-in address. **Use a domain of its own**: an app on a name
below the sign-in host (`preview.lumen.example` for `lumen.example`) can set cookies for the
sign-in host, which signs people out, or leaves them signed in as somebody else after they
sign out. For that reason the installer does not set a preview address by itself.

Every opened preview window gets its own random host name. This way
two projects share neither an origin nor cookies. A one-time start link is valid for 60
seconds; the HttpOnly/Secure host cookie access that follows is valid for at most 15 minutes.
Every request also checks the original Lumen session, the account and the
current project/device permissions. Signing out, archiving or removing permissions ends
access. Lumen cookies, runtime access and SSH keys are not passed to the app.

**Static files** opens `index.html` and relative assets from the review snapshot.
**Running app server** forwards HTTP and WebSockets to the main port (`$PORT`), on
Lumen's computer directly, with an SSH target through the same private tunnel. Run the start command beforehand in the Code chat
or terminal. This way live updates, for example with Vite, work too.
The reverse proxy must forward WebSocket upgrades to the API unchanged.
WebSockets need their own preview origin and the same cookie access;
they check permissions on every message and once per second while idle. Text, binary data
and negotiated subprotocols are preserved. Each API process allows at most
32 connections and messages up to 1 MiB; queues are limited.
External CDN resources stay blocked by the preview CSP.
Without this operator setup, the interface names the missing requirement for apps with a
server of their own; such an app never runs on the Lumen sign-in address.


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
