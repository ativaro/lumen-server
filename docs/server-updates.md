# Server updates

## Goal and contract

Under **Settings → Administration → Server updates**, administrators see which
version is running, whether there is a new one and what it brings, the same for Docker and
cluster. The Docker service prepares new installations automatically by default.
For this it checks the channel every six hours and downloads signed images.
Existing settings are kept. Under **Automatic updates → Change** there is
still the pure notification and the daily automatic installation at
a fixed hour. New daily schedules start at 03:00 in the browser's time zone by default,
like server backups. The displayed zone stays with the schedule. Existing schedules without
a zone still use UTC. A skipped hour moves past the gap and a repeated hour counts only once.
The service checks the time again after downloading and just before maintenance.
Each daily window lasts one hour from the scheduled start. A version without time zones for updates
reads the saved hour as UTC: after going back to one, save the daily time again.
Cancelling it uses up that day's attempt. A new manual booking requires a fresh confirmation.

### Managed Proton services

With an [installation set up for this](inbox-bridges.md), the same
view shows the installed and intended versions of Mail and of the
experimental calendar and contacts service. After the setup, the
operator can also update only one of the two images. Every update
always contains both fixed references. The normal channel without these services stays
unchanged. A server without them installs such a version like any other, with the automatic
installation too. Update services through 2026.12.9 reject the first release that adds
these images. Upgrade the update service first with a release that still omits both.
Where the services run, a version without them is
refused, and so is the way back to one.

Where the services run, a differing data format blocks the direct update, and the first
version that names them has to name the images they already run. With a missing or
invalid signature, unknown protocol or incomplete update there is
no usable offer. The update service signs in to no mailbox. When a version brings
another image of a service, it waits until the services are ready (their
healthchecks); an update that leaves both images alone does not wait for them, so
a service that is not ready does not hold it up.

- **Docker** checks, before the interruption, the previous installation, the
  future Compose configuration and the storage locations. Before the switch,
  restic backs up the stopped services together. If the check fails before
  opening, Lumen restores the previous version. After a successful
  update, with a compatible data format, the normal way back to the previous
  version with current data remains possible.
- **Cluster under Helm or GitOps** (without the update service below) requires an update
  checked in staging and independently confirmed. Release management stops the affected services and lets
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
   browser). Each confirmation applies once to this version. If daily installation is on,
   the update service switches to automatic download when it saves the booking. Both
   changes succeed or fail together. Cancelling the booking leaves automatic download on.
4. On Docker and Kubernetes with the update service, daily and later installations wait for a
   running server backup. **Install now** interrupts it. No new backup starts during installation.
   If the hour expires, the backup continues. A one-time booking expires. A ready daily update
   gets the next day's turn before a new backup can start at the same time. A backup that starts
   before the update's hour and runs past its end every day keeps a daily update from installing:
   give the backup a later time or use **Install now**.
   Lumen waits up to one hour from the chosen start for running tasks, active Drive
   uploads, meeting recordings and calls with at least two people connected, including
   guests. Audio Studio in the browser uses Drive uploads even for short recordings.
   An empty meeting or a person waiting alone does not hold up an update.
   If the meeting service still does not respond after retries (at most five seconds
   in total), Lumen stops waiting for it and the update can proceed. Direct uploads
   to Photos or the Vault, mail and note attachments and files uploaded directly to
   a Code project can be interrupted.
   The whole window must lie within the validity period of the offer. Until the
   installation starts, **Cancel update** works. If the hour has passed, you choose
   again. A started installation or restore continues to a safe
   end.
5. The page shows progress and reconnects by itself after an
   interruption. Then it says **Lumen is up to date** or what did not work
   and what now applies. Versions, identifiers, the last scheduled time and the backup are
   under **Technical details**.

With a cluster under Helm or GitOps, a computer of the operator picks up the order. The server does not remember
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
version left. Where the service has no channel, the notification also ends when the offer handed in has run out.

With every kind of installation, including Helm or without a set-up update service, the
same page shows under “What’s new” the change list that the installed
version brings (`server/lumen_about.json`, newest first). What a not yet
installed version brings is at the top under **New version available**.

The Rust service `updater/` is independent of the application process and its restarts.
Only this service gets Docker access. The native Lumen service (`lumen-backend api`)
translates the authenticated administration calls to a local Unix socket. It
gets no registry credentials, no signing key and no Docker socket.
Where `LUMEN_UPDATER_ADDRESS` (`host:port`) is set, as in a cluster, it reaches the service there over TCP
instead: the first line it sends is the word in `LUMEN_UPDATER_TOKEN`, the second the request. API and worker
both need the two variables, and `LUMEN_UPDATER_SOCKET` naming a file in a folder they share on the data volume,
such as `/data/server-updates/control.sock`: nothing listens there, but the maintenance mark is looked for beside
it. With the default under `/run/lumen-updater` a mark on the data volume holds neither writes nor the worker.
Without a channel the service reports `channel: false`; the page then offers no search and says that new versions
appear by themselves.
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
4. With a scheduled update, first check running work: runs and jobs, code runs at work,
   unfinished Drive uploads updated in the last 30 minutes, active device backups,
   changes being carried out, calls with at least two people connected and meeting
   recordings being handed in. What waits for a person or for a computer to take it
   over, is paused or has failed does not count. With the
   maintenance mark set, check again and, if work is running, leave access
   open. Only then close web access and stop the services. In doing so,
   Lumen waits for its own services without a time limit. For further services,
   their `stop_grace_period` applies.
5. Back up data, database, TLS state, configuration and keys encrypted with restic
   and check the backup. No update without a successful backup. The downloaded OpenCode
   engine is excluded from the backup and kept locally if available.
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
succeed. Before replacing settings or removing any data, the service reads the backup
with `restic check --read-data` and requires exactly one snapshot matching the full saved ID.
If that snapshot is missing, Lumen keeps the existing files, checks the present installation
and reopens it if healthy. It reports the missing backup and stops trying to restore it.
A restore already interrupted may have left incomplete data. In that case access stays
closed if the snapshot is missing. With a verified backup the service restores in place
while access stays closed. The containers
of this installation are created anew, so that aborted Compose intermediate states and
old directory mounts are not taken over. Once the backup is back, a later attempt starts and checks
the previous version and does not bring the backup back again. After a successful installation,
no backup is automatically written over new user data. A later
way back to the previous version is permitted only with an identical data contract number and identical
PostgreSQL image; otherwise an explicitly planned restore
is required. Versions that still have `LUMEN_STORAGE_S3_ORIGINS` need every S3 address in that setting again. After an abort during opening, the service creates only web and worker
anew (a web service that runs is left running) and starts the services; the data already accepted
remains.
Backups are not deleted automatically.

A way back or an opening that fails is tried again by the running service, after 10 seconds and then
with twice the pause each time, at most every 10 minutes: after a power failure the database, the
registry or Docker may be ready later than the update service. Until then the status stays
`recovering` or `opening`, and other requests are refused. The service gives up (`recovery_failed`)
if the backup cannot be read and the existing installation cannot safely reopen. This includes
a missing repository, an incorrect key or a failed integrity check. A restart of the update
service tries once more.
If a booked installation fails, the service stops automatic attempts for that release.
A direct Docker host install that fails before maintenance has no booking and sets no hold.
A deliberate return holds the version you left unless a newer failed release is already on hold.
You can still retry manually.
If the version left is still downloaded after a return, the
page shows only “Install now” for it. If the server does not answer during an update,
no step is marked, because nobody reports it then.
Whoever replaces images on the host by hand voids the release proof previously shown
and switches automatic installation off. The images are not silently treated
as an earlier signed version; the operator chooses the behavior anew.

While the service does not know which release is installed (images built from a source tree or
changed by hand, or a package from before releases named themselves), it offers none: what the channel
names could be older than what runs. The page says so, and the status names the held-back version as
`withheld`. A signed release whose images are exactly the installed ones, from the package or the
channel, is recognised, and offers resume. The service discards any older offer and its
download status as soon as it identifies the installed release. Only a higher sequence
can be an update. Use **Return to …** to go back to a compatible previous version.
If the installed release remains unknown on Docker, the operator can install it manually.
Each command waits until its step is done. While the installed release is unknown, `install`
needs the number: replace `NUMBER` with the sequence in `withheld` once you have checked that it
is the version you want.

```sh
sudo /srv/lumen/lumen updates check
sudo /srv/lumen/lumen updates status
sudo /srv/lumen/lumen updates download
sudo /srv/lumen/lumen updates install --sequence NUMBER
```

That switch has no way back to a release, only the automatic one to the previous images if it fails.

### Why an update did not happen

The page names a reason where the part that failed can say it, and never guesses one.

- The program that converts the database prints one marked line when it refuses. A migration puts its
  sentence into `USING HINT` of its `RAISE`; any other database error becomes one general sentence. The
  update service reads that line from the new API's log before the way back removes the container, the
  release tool from the log of the `migrate` init container.
- Otherwise the update service shows its own fixed sentences, for example that the new version did not
  start healthy. Where a time window passes because something is still running, it says that.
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

Every call of `docker` and `restic` has a time limit, so that one that hangs cannot hold the service
and a closed Lumen for ever: 15 minutes for questions and small steps, 2 hours to start or stop
services, 12 hours for downloads, 48 hours for the backup, its check and the restore. A call that runs
into it counts as failed with an unknown outcome; whatever goes on afterwards reads the state first.

A signed release determines the settings of the installation: services,
commands, mounts, rights and values are in the `compose.yaml` of its version,
and the privileged service executes them. Whoever gets hold of the signing key and the
update channel can thus take over the whole computer. The
update service checks signature and digest, not the content of the file. That it also
takes its own successor from the same release therefore gives the key
nothing it does not already have. Before an update it checks that the installed API supports the maintenance
protocol. Candidates are checked in the same way before the worker starts. The persistent
maintenance mark blocks write access and workers even after a host reboot. What the API
would file on its own waits too: meeting recordings are filed and voice messages get their
text once Lumen has opened.

### Cluster with the update service

The Kubernetes updater has been tried on one real cluster (Kubernetes 1.36, December 2026): installing with a click,
going back, and eight failures on the way, after each of which Lumen came back by itself. The trial versions held the
same application, so an update that changes the database structure has not been tried there, and the service was set up
by hand, not with the chart. Try it on a test cluster first.

Install the release attachment with **Helm 3** in a namespace reserved for Lumen.

```sh
helm upgrade --install lumen ./lumen-server-chart.tgz --namespace lumen --create-namespace --wait
```

The package starts the update service as a Deployment. It uses `kubectl` to manage this release.
The server and the service derive a separate access word from `LUMEN_SECRET_KEY`, whether
Lumen creates the Secret or you supply `secrets.existingSecret`. To keep your own word,
set `updater.existingSecret` to the Secret containing the key `token`. It takes precedence.
The service reads the packaged signed release, public key and channel on startup. It checks
the signature and matches the five application image digests before reporting the installed version.
No initial `offer` is needed. Use **Settings → Administration → Server updates** for updates.

For [Server backup](server-recovery.md), add an SFTP, SMB or S3 destination in Administration, keep the
recovery sheet and enable the nightly schedule. Restore a cluster backup only on a fresh
Docker host. The cluster service handles scheduling, restore tests and retention.
It is separate from the database copy made during an update. Only the save runs in a temporary pod.
The chart prefers the application node for the device backup store. The store can still run
elsewhere, but a server backup needs both on the same node to mount their ReadWriteOnce claims.
The temporary pod uses the API container's user and group and mounts its claims at and below
`/data` and `/service-keys`, including subpaths. Unsupported volumes stop the backup and the
page names the mount. For network policies select `app.kubernetes.io/component: night` together
with the release instance. Allow both the update service and its backup pod to reach the Kubernetes API, DNS and the backup destination (typically TCP 22 for SFTP or 445 for SMB).
Allow one extra pod on this node. It requests 250m CPU and 512 MiB and is limited to one CPU
and 2 GiB. Override individual requests or limits in `updater.backupResources`.
Allow local temporary space for storage files. `updater.backupWorkBytes` defaults to 5 GiB per
batch and a larger file travels on its own. The database volume needs space for a test restore.
Quota and capacity delays have a 15-minute retry interval. An update stops the backup pod
before changing the installation. The service waits up to five minutes for interrupted status
reads. It only clears abandoned restic locks when the pod is gone and all locks bear its name.
Upgrade the chart to apply the 1 GiB service limit and the placement preference.

Its rights are the built-in Kubernetes role `edit`, bound for its namespace only. That is broad on purpose: a later
version finds the rights it needs already there, which the service could never give itself. Be clear about what it
means: inside the namespace it can read and change workloads, Services, Secrets, ConfigMaps and volume claims, run
pods there (also as another ServiceAccount of that namespace), run commands in them and read their logs. It has
nothing outside the namespace and cannot change roles or quotas. So give Lumen a namespace of its own. Where the
namespace has a quota, leave room for a CPU limit of 0.4 and a memory limit of 2 GiB (the service, twice while it
renews itself), for the pod that loads new images (CPU 0.3, memory 1 GiB), for three more pods, and for one volume of
1 GiB.

The installer must be allowed to create the RoleBinding and bind `edit`. Switching an existing
release to the package adds this permission for its service and needs `--reset-values` (see “What
differs from Docker” below). If that is unsuitable or you use
Argo CD, set `updater.enabled=false` and keep your own backup and release procedures.
A quota shortfall can make `--wait` fail while the application is already running.

The source chart and local builds leave the service off. To opt in with a build of your own,
provide the updater image, pin all six images by digest and set `updater.enabled=true`,
`updater.registry`, `updater.publicKey` and optionally `updater.channel`. With no packaged
release, identify the installed version once with
`kubectl exec -i deploy/<release>-updater -- lumen-updater offer < release.json`.
A signed Docker package made without a channel and public key has no companion chart.

An install then goes like this. The new images are loaded on the application's node while Lumen stays open. If the
release brings a new update service, that one takes over first. Only then is Lumen closed: the web Service points to
a holding page of the update service (503 with `Retry-After`; API calls are tried again by the open page), the
application stops, the database is copied inside the same Postgres, and the images are swapped by digest in every
workload that uses them. If the new version does not start or does not pass the check, every changed workload gets its
pod template of before back as a whole, old images included, and the copy becomes the database again. Every workload
whose image was changed has to get ready, also the backup and diagnostics services. After a success "Return to …" works
as with Docker.

The update service claims the application's StatefulSet with the `org.lumen.busy` annotation before making changes.
It keeps the claim through any rollback. A booked update waits for another writer and shows who is working and
since when. Direct requests to download or roll back are declined while the server is busy.

Other writers, including backup tools that stop the application, must claim it the same way. Use a distinct owner
and a fresh ID for each operation. The owner `<release>-updater` is reserved for the update service across restarts.
A backup tool could use the following annotation value.

```json
{"owner":"backup","operation":"snapshot","since":"2026-12-27T09:30:00Z","id":"7261ac8d-2f5f-4c20-811d-a4d19c877df0"}
```

Set the annotation only if absent, conditional on the resource version you read. Remove only your own value.
If a tool left a claim behind, set `release` to the Helm release name. Read the resource version and claim together
in the installation's namespace. Confirm the identified operation has ended, then set `version` to the first line.
If the object changed, read and check both lines again.

```sh
kubectl get "statefulset/${release}-app" -o jsonpath='{.metadata.resourceVersion}{"\n"}{.metadata.annotations.org\.lumen\.busy}{"\n"}'
kubectl annotate "statefulset/${release}-app" org.lumen.busy- --resource-version="${version:?}"
```

What differs from Docker:

- Only images change. New settings, services or variables of a version do not arrive; the chart stays with whoever
  operates it. A version with a part that runs in no workload is refused.
- The service copies the database on the same PostgreSQL server. The copy excludes application files and
  database roles. Keep separate backups in case the volume is lost. The preflight needs twice the database
  size plus 1 GiB free. If space is short, Lumen stays open and the service stops automatic attempts for
  this version. You can try again manually after making room.
- The first change to the update service itself also needs a valid booking. A rollout
  already started can finish after the hour ends. A failed rollout ends its booking.
  The service keeps both image references and retries a failed return before accepting another release.
- If a running database backup prevents the copy, the service saves the booking and the reason before
  reopening Lumen. A restart before the copy is confirmed also preserves the booking. The service retries
  within the original hour. Once it expires you choose again.
- The next preflight removes the previous copy `lumen_update_<id>_before` even if the new update has to
  wait or fails the space check. The service clears its name from the page before deleting it or using it
  as the live database during a restore. It removes the failed version's data (`lumen_update_<id>_failed`)
  as soon as the restore succeeds to free disk space.
- Workloads whose label `app.kubernetes.io/instance` (of their pods, else of the object) names another release are
  left alone; without the label they count as this installation's.
- The service swaps no image of a Proton service (a set with the label `org.lumen.bridge`). A version that names
  another image than such a service runs is refused; install it the previous way. Where no such service runs, or they
  run exactly the named images, it installs like any other. A version that brings a new update service is judged by
  that one, after it has taken over. “Return to …” leaves these services as they run.
- On a chart upgrade, explicit image settings (`images.api`, `images.web`, `images.code`, `images.database`,
  `images.backups`, `updater.image`) win. Otherwise Helm 3 keeps a running image only if the updater
  Deployment already exists and the image comes from the service's registry, then uses the package images,
  then the source defaults. On the first switch from a source or registry installation to the package, add
  `--reset-values` and give the installation's own settings again (`helm get values <release>` shows them),
  without `images.*` and `updater.*`: the package brings its own registry and key. Of those, repeat only
  `updater.existingSecret`, `updater.backupResources` and `updater.backupWorkBytes` if they were set, and
  `updater.enabled=false` if the service should stay off. Whatever is left out goes back to its default.
  Without the flag Helm takes the previous values over, old images included, and the service cannot tell
  which version runs. The same command repairs such a switch. When `org.lumen.busy` is present, wait and
  retry the upgrade.
- Offline templates, `helm rollback`, reinstallation and explicit image overrides can put older images on
  a newer database. A manual change can leave the installed version unknown and automatic installation
  off. Use the service for version changes. Helm 4 and Argo CD with the updater are unsupported.
- The meeting service stays with whoever operates the chart; the update service does not install or renew it.

### Cluster under Helm or GitOps

This applies to a cluster without the update service, that is without `LUMEN_UPDATER_ADDRESS`.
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
it. Keep your own settings in `.env` and `compose.override.yaml`. Both apply at every start.
A release leaves these files alone. A restore can bring back the copies in the snapshot.
New variables in `compose.yaml` need defaults there.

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
./lumen updates start --directory /srv/lumen/instance
./lumen updates status --directory /srv/lumen/instance
```

It sets up the update service with the channel, registry and verification key of the package and
starts it. A published container package also contains the fixed image reference
of the service; in the source repository the image is built when needed, there nothing brings
a channel with it: registry and verification key are named as below (`--registry`,
`--public-key`), a channel only if there is one (`--channel`). After that the separate container `<installation name>-updater` runs with a
restart rule. Its configuration is private under `<data folder>/updater`, the
socket under `<data folder>/updater-api`. The short socket path inside the containers
is `/run/lumen-updater/control.sock`; long installation paths also work.

The key in the package is the public part (a PEM file with an Ed25519 key).
The private signing key stays exclusively with release creation. Whoever does not trust the
package obtains the key through a separately verified route and specifies it
with `--public-key`: what the operator names takes precedence over the package.

Own channel, own registry:

```sh
./lumen updates configure --directory /srv/lumen/instance \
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
Keep free space on the Docker data volume. The size of the next incremental restic backup
is unknown before the services stop. If the disk fills up during backup, Lumen may stay
closed until there is room to write again.

If the web interface is unreachable, run these host commands one at a time.
Each one first confirms acceptance, then waits until its step is done and says whether it
worked; if not, it prints the reason and fails. `install` takes the downloaded version;
`--sequence NUMBER` still names one and is required while the installed version is unknown.

```sh
./lumen updates check --directory /srv/lumen/instance
./lumen updates download --directory /srv/lumen/instance
./lumen updates install --directory /srv/lumen/instance
```

For a separate rollback, use `./lumen updates rollback --sequence NUMBER --directory /srv/lumen/instance`
with the sequence of the previous version. Interrupted transactions are resumed on
restart of the updater container and then tried again by themselves. On `recovery_failed`, do not
force any manual release of web access, and running the same command again alone changes
nothing. Repair the backup in `updater/backups` in the data folder, which opens with
`updater/backup.key` (the cause is in `updater/diagnostic.json`), and then restart the updater
with `sudo /srv/lumen/lumen updates start --directory /srv/lumen/instance`. To read the backup as the updater does,
before or after a repair, run this on the host:

```sh
sudo docker exec lumen-server-updater restic --no-cache -r /srv/lumen/instance/updater/backups -p /srv/lumen/instance/updater/backup.key check --read-data
```

Both commands are for an installation with `install.sh` in its standard folder. If Lumen is in another folder, put
that in place of `/srv/lumen`; with a data folder of your own, put it in place of `/srv/lumen/instance` (from a
source tree, the program is `./lumen`); with an installation name of your own, the container is
`<installation name>-updater`.

### Without a channel, and without Internet

The release channel is voluntary. A package that names none, or `--channel none` when setting up,
leaves the update service without one (`"channel": false` in the status): it fetches nothing by
itself, and everything else works as before. Whoever operates the server hands the signed release
list in, in the same form as the public channel serves it:

```sh
sudo docker exec -i lumen-updater lumen-updater offer < release.json   # container: <installation name>-updater
```

The text goes the same way as a fetched one: signature, registry, expiry, format and the version
number (nothing older, and the same number never with other content). A refusal prints the reason and
ends with an error; it changes nothing. The text of the release that is installed is always taken, however old it is:
it tells a service that does not know which version runs. A server without Internet should also be set up with
`--channel none`: while a channel cannot be reached, its failing check shows as an error, and nothing
is downloaded or installed by itself.

The status names the SHA-256 of the signed bytes of the installed and of the offered release
(`current_sha256`, `candidate_sha256`). For a file of the channel the same sum is

```sh
jq -r .payload release.json | base64 -d | sha256sum
```

The images still come from the registry that the signed list names. One that is already on the server
is not requested again. For an offline Docker update, load the images locally first.
If the API image omits OpenCode and the required version is not already cached, also place
the matching `opencode-linux-x64-baseline.tar.gz` in `app/code-runtime/engine/` under the
data folder before `updates download`. The new release pins the archive in `deploy/engine/upstream.json`.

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

If you roll back to an app version that predates [server backups](server-recovery.md), scheduled backups stop and the app cannot show settings or warnings. Arrange an independent backup before rolling back and keep it running until you have verified a new scheduled snapshot.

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
