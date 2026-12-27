# Server updates

## Goal and contract

Under **Settings → Administration → Server updates**, administrators see which
version is running, whether there is a new one and what it brings, the same for Docker and
cluster. The Docker service prepares new installations automatically by default.
For this it checks the channel every six hours and downloads signed images.
Existing settings are kept. Under **Automatic updates → Change** there is
still the pure notification and the daily automatic installation at
a fixed hour (stored in UTC, shown in the browser's time).

### Managed Proton services

With an [installation set up for this](inbox-bridges.md), the same
view shows the installed and intended versions of Mail and of the
experimental calendar and contacts service. After the setup, the
operator can also update only one of the two images. Every update
always contains both fixed references. The normal channel without these services stays
unchanged. The automatic preparation runs according to the chosen
setting. You always install an update with bridge services yourself, now or later,
even with daily installation switched on earlier.

A differing data format blocks the direct update. With a missing or
invalid signature, unknown protocol or incomplete update there is
no usable offer. Reachability is checked during installation.
At least one active linked account is required. For all
active assignments Lumen checks the sign-in, the mail folders, calendar and the address book.
No message is sent and no event or contact is written.

- **Docker** checks, before the interruption, the previous installation, the
  future Compose configuration and the storage locations. Before the switch,
  restic backs up the stopped services together. If the check fails before
  opening, Lumen restores the previous version. After a successful
  update, with a compatible data format, the normal way back to the previous
  version with current data remains possible.
- **Cluster** requires an update checked in staging and independently
  confirmed. Release management stops the affected services and lets
  the Lumen updater back up every volume encrypted with restic and
  read it completely. The duration depends on the amount of data. Only then
  does it install the new services with access closed. On an error it tries to put
  the old bridge images back with the previous volumes. Access
  stays closed for inspection. A restore writes into a
  separate empty volume. The rollback path of the rest of the server must be checked
  independently.

### Install an update

1. The page shows **New version available** and briefly what is new, plus notes about your
   computers and, if a direct way back is not possible, about the way back.
2. Choose **Install now** and confirm once. The confirmation says that Lumen
   is briefly unreachable, that a backup is made first and what happens to running
   tasks.
3. Whoever does not want it now chooses **Later** and a time today (time zone of the
   browser). Every yes applies exactly once to this version. With Docker it replaces a
   previously chosen daily installation with automatic preparation. That stays
   so even when cancelled.
4. Lumen waits up to one hour from the chosen start until no more tasks are
   running. The whole window must lie within the validity period of the offer. Until the
   installation starts, **Cancel update** works. If the hour has passed, you choose
   again. A started installation or restore continues to a safe
   end.
5. The page shows progress and reconnects by itself after an
   interruption. Then it says **Lumen is up to date** or what did not work
   and what now applies. Versions, identifiers, the last scheduled time and the backup are
   under **Technical details**.

With the cluster, a computer of the operator picks up the order. The server does not remember
when that computer last reported; if the installation does not begin five minutes after
the chosen time, the page says that this computer must be on.

The device hint uses only the last reported versions of your own
paired desktop computers. It cannot detect a running folder synchronization.
The signed release notes can contain own lines, for example

```text
Updating Lumen is now one button.
Lumen-News-de: Updaten geht jetzt mit einem Knopf.
Lumen-Desktop-Minimum: 1.2.0-270
Lumen-Desktop-Impact: Synchronization can stop after a permanent deletion.
```

“What’s new in it” shows the lines with `Lumen-News-de:` in German, otherwise the
ordinary English lines.

If version information is missing or not comparable, check the notes
manually. The absence of a warning does not confirm compatibility.

### Notifications

Every new version appears once in the existing notification inbox
of the active server administrators. Personal delivery rules and the quiet time continue to
apply. The notification leads directly to the Server updates page. If an update
does not work, the same notification is amended.
If a time window is missed, Lumen reminds once per plan to decide
again. After a deliberate return to the previous version, no notification stays open for the
version left.

With every kind of installation, including Helm or without a set-up update service, the
same page shows under “What’s new” the change list that the installed
version brings (`server/lumen_about.json`, newest first). What a not yet
installed version brings is at the top under **New version available**.

The Rust service `updater/` is independent of the application process and its restarts.
Only this service gets Docker access. The native Lumen service (`lumen-backend api`)
translates the authenticated administration calls to a local Unix socket. It
gets no registry credentials, no signing key and no Docker socket.
In the API container, the updater checks only through `lumen-backend update-probe`
(maintenance protocol, status response, running work); Python is not used for this.

A release package brings the address of its channel, the registry of its images and the
public verification key with it (`update-source.json`, `release.pub`). The channel is
public: the update service reads the signed `release.json` and downloads the images
without sign-in. The signature remains mandatory; without the verification key nothing is
set up and nothing installed. Whoever uses an own or private channel
names channel, registry and key themselves and signs in only then (below).

## Installation transaction

1. HTTPS without redirects; check Ed25519 signature, expiry time, increasing sequence,
   complete image group and SHA-256 references.
2. Download all images, with a private channel using the update service's own Docker
   sign-in. Where the images come without OpenCode, the new API image then downloads it from its makers into
   `app/code-runtime/engine/`, with that one folder and without database and keys; if it cannot, the old version
   keeps running and the message names the reason. Until then, running services and data remain unchanged.
3. Read the `compose.yaml` of the version from its API image and check it with the new
   images, `.env` and `compose.override.yaml`. If they do not fit together,
   the process ends here without an outage.
4. With a scheduled update, first check running work. With the
   maintenance mark set, check again and, if work is running, leave access
   open. Only then close web access and stop the services. In doing so,
   Lumen waits for its own services without a time limit. For further services,
   their `stop_grace_period` applies.
5. Back up data, database, TLS state, configuration and keys encrypted with restic
   and check the backup. No update without a successful backup. The downloaded OpenCode is left out; after a restore
   Lumen downloads it again.
6. Atomically replace `compose.yaml` and image references, start all services except the
   public web access and check their healthchecks as well as the actual
   HTTP application.
7. Record the checked version permanently, then open write access and web access.
   Services that only the version left had are removed, as are images that
   neither the running nor the previous version uses.
8. Renew the [update service itself](#the-update-service-renews-itself) if
   the version brings a different one.

An abort before successful completion leads, on restart, to resuming
the previous version, with its `compose.yaml` and images. The page then states the
reason: interrupted by a restart, did not start healthy, or backup did not
succeed. After a
failed candidate, the checked backup is restored with access closed.
In doing so, the containers
of this installation are created anew, so that aborted Compose intermediate states and
old directory mounts are not taken over. After a successful installation,
no backup is automatically written over new user data. A later
way back to the previous version is permitted only with an identical data contract number and identical
PostgreSQL image; otherwise an explicitly planned restore
is required. After an abort during opening, the service creates only web and worker
anew and starts the services; the data already accepted remains. A failed
resumption, too, can be continued by a restart after the cause has been fixed.
Backups are not deleted automatically.
After a failed update or a deliberate return, the
affected version stays stopped for automatic installation. Only a new
version or an explicit manual attempt lifts this limit.
If the version left is still downloaded after a return, the
page shows only “Install now” for it. If the server does not answer during an update,
no step is marked, because nobody reports it then.
Whoever replaces images on the host by hand voids the release proof previously shown
and switches automatic installation off. The images are not silently treated
as an earlier signed version; the operator chooses the behavior anew.

### Why an update did not happen

The page names a reason where the part that failed can say it, and never guesses one.

- The program that converts the database prints one marked line when it refuses. A migration puts its
  sentence into `USING HINT` of its `RAISE`; any other database error becomes one general sentence. The
  update service reads that line from the new API's log before the way back removes the container, the
  release tool from the log of the `migrate` init container.
- Otherwise the update service shows its own fixed sentences, for example that the new version did not
  start healthy. Where a time window passes because tasks are still running, it says that.
- The release tool sends its sentence with `report`. Before the claim, quota, node, settings and a
  version that does not fit end the booking, and the same offer can be booked again; running tasks, a
  server that is not ready and the bridge services keep it for another try within its window, as does
  any other check that does not pass: the page says only that, the log says which one. After the
  claim the delivery is a failed one, and the offer stays used up until the operator offers again. A
  version before this one refuses the reason, and the report then goes without it.
- Without a reason the technical details say where to look: `updater/diagnostic.json`, or the
  `ship-*.log` files on the computer that installs the updates.

## Limits and abuse cases

Socket: only root and the UID of the Lumen API; additional admin/CSRF check in the API.
No freely selectable commands, file paths or download sources through the interface.
Signed metadata is checked again before it is used. A copied old
or altered publication is refused. Subprocess output does not get
into the API result, with one exception: a line that starts with `Lumen-Update-Reason: ` carries a
sentence Lumen or its release tool wrote itself, as `{"de":…,"en":…}`, each at most 400 bytes and
without control characters, checked again where it is accepted. A failed subprocess stores a
shortened diagnosis under `updater/diagnostic.json` (readable only on the host, mode 0600): the first
command that failed during a switch, later ones below it, and the end of the new API's log.
Registry tokens, Basic sign-in and installation secrets are removed in the process.

A signed release determines the settings of the installation: services,
commands, mounts, rights and values are in the `compose.yaml` of its version,
and the privileged service executes them. Whoever gets hold of the signing key and the
update channel can thus take over the whole computer. The
update service checks signature and digest, not the content of the file. That it also
takes its own successor from the same release therefore gives the key
nothing it does not already have. Before an update it checks that the installed API supports the maintenance
protocol. Candidates are checked in the same way before the worker starts. The persistent
maintenance mark blocks write access and workers even after a host reboot.
### Cluster under Helm or GitOps

The existing release management checks the staging acceptance and the independent,
signed decision for the target version. It provides the offer through
`lumen-backend update-probe managed` in the API container, picks up a
due order there once and reports the result back. This mode of operation
requires a compatible server version and a regular fetch at the operator.
Without an offer, the news stays visible. The page shows the last
provided status. The browser has no cluster rights.
The Docker service is not involved here.

The status is under `$LUMEN_DATA/server-updates/` on the shared,
durable file system of API and worker. The file system must support locks and
atomic renaming. An unconfirmed update stays with the operator for
clarification and does not trigger a second installation.

Which version is installed is stated by the running program: the release build gives
it its commit (`LUMEN_SOURCE_REVISION`). If the offered version is running,
it is installed; if after a completed update the
previous one is running again, that is what it says; if a third one is running, the offer no longer applies. Without
this identifier (own builds, older images), the operator's report counts.

### Limits of restoring


External storage targets are not rewritten. The automatic return requires
that releases with an unchanged data contract number make no incompatible
changes there. Such an update needs its own operating approval.

## What an update brings

Everything a version changes: the images, the settings of the installation, the
update service and the two programs on the server (`lumen`, `updates`). After **Install
now**, no terminal is needed for this. Images and settings are in the
data folder: `images.env` and `compose.yaml`. The `compose.yaml` is that of the installed
version; the update service reads it from the API image (`/app/compose.yaml`), whose
digest is in the signed release. It has no version of its own. “Return to …” brings
back the settings of the previous version, a restore those that last
ran. `./lumen` uses the same file, even from an older package.
`./lumen install` writes it together with the images (self-build with `--build`);
if an update service is running, a package takes over neither images nor settings.

Do not change the `compose.yaml` in the data folder by hand: the next update replaces
it. Your own things belong in `.env` and `compose.override.yaml`; the
update service never writes either, and both apply at every start. The service adds no values
to `.env`: a new variable in the `compose.yaml` needs a default value there.

### The update service renews itself

The signed release names the update service of its version under `images.updater`,
with digest and from the same registry. If it differs from the running one, the following
happens after the new version has been opened, without a further click:

1. The running service starts the new one beside it (`<installation name>-updater-next`).
   The new image itself determines which options it runs with.
2. The new one checks data folder, settings and backup program and reports
   that it is ready.
3. Only then does the old one release the lock. The new one takes over, removes the old one
   and is named like it.
4. It writes the programs `lumen` and `updates` of its version into the package folder
   (`/srv/lumen`) and notes its image there (`updater.image`). This is done by a
   short-lived container without network and without Docker socket that sees only this
   folder. The verification key and update source in the package are never written.

If the new one does not become ready, the old one stays, and the page says so; the new version
of Lumen runs anyway, and the next update tries again. After a
power failure both start; whoever gets the lock is the service, clears the other
away and catches up on the renewal. “Return to …” never brings back an older
update service. A release without `images.updater` leaves the running one as it is.

**Once by hand:** An update service from v2026.12.1 cannot renew itself yet.
It installs the new version of Lumen as usual, and the page then says what is
missing. Running the install command from the README once on the server (it leaves
data and keys alone) brings the new service; after that a
terminal is never needed again. Without this step it would only work if a release gave one of its
services Docker access; only the update service has that.

A service built in the source repository writes nothing into the source tree.

By hand, `updates start` replaces a stopped or different update service and
leaves a matching one running; during an update process it aborts. It requires
the `compose.yaml` in the data folder (`./lumen install` creates it). In the source repository
it builds the image beforehand (the Docker build cache is used), in the package
Docker downloads the image (with a private registry using the host's sign-in,
`docker login`). Only take the newer version: an older package also replaces a
newer service.

Compose does not take over a changed setting of a named volume as long as
the volume exists; this applies to the update service as to `./lumen`.

### Your own `compose.override.yaml`

The update service loads `<data folder>/compose.override.yaml` like `./lumen`; your own
mounts and settings are kept on update, return to the previous version and
restore. The service runs in a container that sees only the data folder of the host:

- Use absolute paths; `~` and `${HOME}` point elsewhere there.
- Files that Compose itself reads (`env_file`, `extends`) belong in the data folder.
- It stops your own additional services during the update and starts them again. If
  one does not start, the update fails, and the resumption can also fail.
- An update removes containers of the same project name that are neither in `compose.yaml` nor in your own
  file.
- If it cannot read the file or it does not fit the new version, the
  update aborts before anything is stopped.
- If at start the source of a mount with `create_host_path: false` is missing,
  the update fails and so does the restore; access stays
  closed until the source is back and the update service has been restarted.

## Implementation and checks

### Setup on the Docker host

From a release package, one command is enough, without a question and without sign-in:

```sh
./lumen updates start --directory /srv/lumen
./lumen updates status --directory /srv/lumen
```

It sets up the update service with the channel, registry and verification key of the package and
starts it. A published container package also contains the fixed image reference
of the service; in the source repository the image is built when needed, there nothing brings
a channel with it, and everything is named as below (`--channel`, `--registry`,
`--public-key`). After that the separate container `<installation name>-updater` runs with a
restart rule. Its configuration is private under `<data folder>/updater`, the
socket under `<data folder>/updater-api`. The short socket path inside the containers
is `/run/lumen-updater/control.sock`; long installation paths also work.

The key in the package is the public part (a PEM file with an Ed25519 key).
The private signing key stays exclusively with release creation. Whoever does not trust the
package obtains the key through a separately verified route and specifies it
with `--public-key`: what the operator names takes precedence over the package.

Own channel, own registry:

```sh
./lumen updates configure --directory /srv/lumen \
  --channel https://updates.example.org/stable/release.json \
  --registry images.example.org/lumen --public-key /path/release.pub
```

The channel is read without redirects and must use HTTPS. The registry has
the form `host/name`; it may be on a different computer from the channel.

Private channel: `--login` asks once on the host for the package user and a
hidden read token (only in a terminal). Both are stored privately in
`<data folder>/updater/config.json`, are used only for channel and image download and
are missing from every output. With sign-in, registry and channel must have the same host name,
so that the credentials go to no stranger; without sign-in the rule does
not apply. Access with write permissions does not belong here, reading is enough. A later
`updates configure` without `--login` replaces the sign-in with none.

Back up `updater/backup.key` together with the protected configuration separately.
The local encrypted repository is a rollback path for the update process, not a
substitute for a backup on another volume. Backups are not
cleaned up: their storage use and retention deliberately stay with the operator.

Host commands in case the web interface is unreachable:

```sh
./lumen updates check --directory /srv/lumen
./lumen updates download --directory /srv/lumen
./lumen updates install --sequence 42 --directory /srv/lumen
./lumen updates rollback --sequence 41 --directory /srv/lumen
```

The installation first answers with acceptance of the order; `updates status`
reports the actual completion. Interrupted transactions are resumed on
restart of the updater container. On `recovery_failed`, do not force any
manual release of web access: check the backup, free storage and
container errors on the host and then restart the updater.

### Create releases

Build and check all images including the updater, push them to the registry
and determine their actual SHA-256 digests. The packaging tool gets the
channel address and the public key as input; these are the only places
of these values, the source code contains no address:

```sh
python3 deploy/container_release.py build --output /path/release-42 --registry images.example.org/lumen \
  --photo-models /path/photo-models --channel https://updates.example.org/stable/release.json \
  --public-key /path/release.pub --deny /path/blocklist.txt
```

The package then contains `update-source.json` (channel and registry of the images) and
`release.pub`. Signed channel metadata and the package with its release identifier are created
afterwards with the digests of the pushed images and the private key, which never gets into a
package or image (`--channel` and `--public-key` always together):

```sh
python3 deploy/container_release.py --output /path/release-42 \
  --api-image images.example.org/lumen/lumen-server-api@sha256:API_DIGEST \
  --web-image images.example.org/lumen/lumen-server-web@sha256:WEB_DIGEST \
  --code-runtime-image images.example.org/lumen/lumen-code-runtime@sha256:CODE_DIGEST \
  --rest-image images.example.org/lumen/lumen-rest-server@sha256:REST_DIGEST \
  --updater-image images.example.org/lumen/lumen-server-updater@sha256:UPDATER_DIGEST \
  --channel https://updates.example.org/stable/release.json --public-key /path/release.pub \
  --version 1.2.0 --sequence 42 --schema 2 --expires UNIX_TIMESTAMP \
  --notes-file /path/release-notes.txt --signing-key /path/release.key
```

`build` builds the backup's image (`lumen-rest-server`) like the others; it is pushed to the
same registry, and its digest comes with `--rest-image`. All images of one
publication, including those of the backup and the updater, must come from the registry of the
API image. The tool names the database image itself: the unchanged copy
of PostgreSQL in this registry (head of `deploy/container_release.py`). The package
is created, as with `build`, from a clean export of `HEAD` (source notice with the line
`Revision:`); the tool aborts if the tree is not clean or an image present on this
computer was built from another revision (label
`org.opencontainers.image.revision`; missing images are named and not checked). A package created with a signature
contains its own release identifier (`installed-release.json`). With it the
update service knows the installed version and already offers the way back after the first
update.

The placeholders must contain real checked digests or a future UTC point in time
respectively. Every change gets a higher sequence, including a renewed release
of the same visible version. `schema` denotes the backward-compatible
data contract group. Raise it on incompatible data changes; do not keep the earlier
number merely for a more convenient rollback. With migration 433 (it removes a
column) it is at least 2.

Publish the signed `release.json` under the channel address that the package
names; the channel serves it without redirect. The source-free package additionally contains
its own file list and checksums. Sign only after container, function
and restore checks. Whoever maintains the channel page needs
write permissions there, no reader and no update service.

The old source archive updater together with its separate host web interface has been replaced by this
path. The standalone export/restore of older installations through
`deploy/recovery.py` remains separate; no old data is automatically
taken over or deleted.

Sources: `updater/src/` (Rust runtime), `deploy/container/compose.yaml`
(settings; `deploy/Dockerfile` puts them into the API image),
`rust/src/server_updates.rs` (admin bridge, maintenance lock and notification),
`web/src/server-updates.tsx` (existing Panorama settings),
`deploy/container/updates` (host setup), `deploy/Dockerfile.updater` (image).

```sh
cargo test --locked --manifest-path updater/Cargo.toml
cargo clippy --locked --manifest-path updater/Cargo.toml --all-targets -- -D warnings
python -m pytest tests/test_rust_server_updates.py tests/test_container_release.py
python -m pytest tests/test_source_installer.py
npm --prefix web run build
```

Acceptance: invalid signature, old sequence, wrong digest, wrong verification key,
refused sign-in of a private channel, non-administrative access, parallel orders, active work, successful
installation, failed start and process abort with recovery.
Browser check in the existing Panorama layout including narrow view.

A publication additionally requires the normal release and
security checks. A valid signature alone is not a CVE check result.
