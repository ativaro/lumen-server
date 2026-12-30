# Lumen Server: storage classes

Under **Settings → Administration → Storage locations**, the server administration manages storage targets and five classes:

- **User files** (`data`): new Drive uploads, new file versions and deliberately saved copies.
- **Photos** (`photos`): new photo originals and previews; its own assignment,
  independent of the logical Drive library folder. It starts on the same target as
  user files.
- **App data** (`app_data`): new conversation context files, note attachments and generated reports/audio files. Memory and note texts stay in PostgreSQL.
- **Vaults** (`vault`): encrypted KDBX versions. Like Photos they start on the same target as user files; a target of their own is recommended.
- **Backups**: restic repositories of newly connected devices. Already connected devices keep their target, also when restored onto another device.

The PostgreSQL database, note texts and temporary processing stay local. This is not a moving of the whole server data directory. User files, Photos, vaults and app files may stay on the server's own disk; without a backup there is then no second copy if that disk fails. Backups need additional storage (and so does every class with `LUMEN_EXTERNAL_CONTENT_ONLY=true`); the previous local restic service stays readable for restores. Existing files are linked with `local-data`, existing devices with `local-backup`. A new default moves no data. Older versions also stay readable at their original target.

## Large device backups

The native client uploads restic data blocks one after another; checks and
restores continue to read in parallel. The server additionally keeps a
separate upload place free for restic lock files of at most 4 KiB, so that
long backups can renew their lock. Both places are limited;
authentication, storage budgets and overwrite protection continue to apply.
This behavior is independent of the chosen S3, file system or REST target.

## Disk, SMB or NFS

The server starts independently of external volumes. Database, sign-in,
settings, conversation texts and engine working directory stay on local
system storage. Only accesses to the missing target are refused.

1. On the **local system drive**, create a permanent root used exclusively for Lumen,
   for example `/srv/lumen/storage` (root, mode 0755).
   Never replace this root itself with an external drive.
2. Mount volumes or NAS as **sub-mounts** underneath it, for example
   `/srv/lumen/storage/nas`. Optionally configure on the host: `nofail`, for
   network shares additionally `_netdev` and suitable timeouts. No
   `RequiresMountsFor`/`WantsMountsFor` dependency of Docker on these targets.
   Do not use automounts that already force a mount when reading status.
3. Bind only the stable local root into api and worker. `rslave` passes
   later mounts and unmounts from the host on into running containers. Prerequisite:
   a Linux Docker host with shared mount propagation of the root file system
   (`findmnt -T /srv/lumen/storage -o TARGET,PROPAGATION`). Docker Desktop does not support
   this propagation; use an appropriately set up Linux host there.
   Example for `compose.override.yaml` in the installation's data folder (keep existing
   image/volume entries). `./lumen` and the update service load it;
   [limits of this](server-updates.md#your-own-composeoverrideyaml):

```yaml
services:
  api:
    volumes:
      - type: bind
        source: /srv/lumen/storage
        target: /storage
        bind:
          create_host_path: false
          propagation: rslave
  worker:
    volumes:
      - type: bind
        source: /srv/lumen/storage
        target: /storage
        bind:
          create_host_path: false
          propagation: rslave
```

4. **On the volume actually mounted**, set up a dedicated empty
   Lumen folder, e.g. `nas/lumen`. UID/GID 10001 needs access.
   There, create a regular file `.lumen-storage` with a unique identifier,
   such as `example-nas-lumen-01`. Never create it in the empty local mount point!
5. Approve the target in `.env` (file content, not a shell command):

```dotenv
LUMEN_STORAGE_ROOTS='{"nas":{"title":"Example NAS","path":"/storage/nas/lumen","marker":"example-nas-lumen-01"}}'
```

Your own lines in `.env` are allowed. Neither change the lines that Lumen generated
nor set them a second time; `LUMEN_*_IMAGE` does not belong in `.env`.

After recreating api/worker once, the directory is available for selection.
“Check and add” checks writing, reading, overwrite protection and deleting
of a small test file. It uses its own subfolder per target. The
share must support atomic hard links and fsync; otherwise it is not
activated. Symlinks as storage folder, identifier file or object are blocked.

**Converting existing direct mounts:** bindings such as
`/mnt/nas/lumen:/storage/nas` prevent the container from starting if the source directory
is missing. Replace them with the stable root, instead of having Docker wait for the external drive.
Do not move existing data: an optional host bind mount
can provide the previous Lumen folder under the new root. Keep the previous
container path, the target ID and the marker; then no
file references change. With different container paths, adjust only the affected approval in
`LUMEN_STORAGE_ROOTS`. Check the new configuration with `docker compose config --quiet`
and recreate only api/worker; keep images and data volumes.

If a sub-mount or its identifier file is missing, the storage administration shows
“Storage unavailable”. Settings stay editable and text conversations
work. If the additional report file of a conversation cannot be saved because of an
unreachable or full target, the answer is kept
in PostgreSQL; no replacement file is created locally. The event
`task.artifact_unavailable` records this. File, audio and routine tasks
are not reported as successful if required content is missing.

As soon as the host mounts the target again, Lumen detects it at the next access;
no restart of the server is necessary. Network mounts can hang for kernel reasons:
`nofail` protects the boot, but does not replace suitable I/O timeouts of the NAS mount.
A failed local database/system disk does not fall under this protection.

**After restoring a server on another machine**, bring back the existing folder with its `.lumen-storage` file and
use the same key in `LUMEN_STORAGE_ROOTS` as before (`nas` in the example above). The key belongs to the storage location and
cannot be changed there. If you do not remember it, open the location with **Edit**: until its folder is set up again,
the key stands under **Available on the server**. With a new, empty folder the notice goes away, but the files are still missing.

Technical basis: [Docker bind propagation](https://docs.docker.com/engine/storage/bind-mounts/).

## S3 compatible

An existing private bucket and a service access restricted to this bucket are necessary. No buckets or cloud contracts are created.

In **Settings → Administration → Storage locations**, choose **Add storage → Cloud / S3**.
Enter the service address (for example, `https://s3.example.org`), name, bucket, optional
prefix, region and both keys. Use the origin only, without credentials or a path. HTTPS verifies
the certificate. HTTP leaves the connection unprotected. No server configuration or restart is needed.
To restrict where Lumen can connect, the operator can filter outgoing traffic with a firewall or a Kubernetes NetworkPolicy.

Path-based S3 addressing is used. Rights: GetObject, PutObject and DeleteObject under `<prefix>/lumen/*`; ListBucket is not required for Lumen operation. The target must support conditional PutObject with `If-None-Match: *`. The connection test refuses a service that overwrites existing content.

Access keys are encrypted with the existing server secret and never returned through the settings. They can be replaced on the target through **Rotate access keys** after a renewed check. Address, bucket, prefix and target identity stay immutable so that existing files remain reachable. For another storage location, create a new target.

## Backups, capacity and recovery

The external backup connection provides the [restic REST protocol](https://restic.readthedocs.io/en/stable/100_references.html#rest-backend). The desktop keeps its previous device credentials. S3 keys do not leave the server. Deleting stays limited to restic locks, existing backup blocks cannot be overwritten. `LUMEN_BACKUP_QUOTA_BYTES` applies per device repository, by default 100 GiB.

Files have no per-account quota by default. To set one, give `LUMEN_USER_QUOTA_BYTES` (in bytes) to both `api` and `worker`; with Docker, add it to `environment` of both in [`compose.override.yaml`](server-updates.md#your-own-composeoverrideyaml). A storage target's budget, where one is set, and the disk reserve apply independently.

Direct file uploads stay limited to 64 MiB and backup blocks to 128 MiB. Larger Drive files use the resumable upload in chunks of up to 4 MiB; a file is limited by free space, a set quota and a set budget, and on S3 to 312 GiB (multipart parts of at most 32 MiB). S3 reads are done by ranges: at first and after a position jump 1 MiB, during continuous reading 2 and then 4 MiB. The retained range cache is limited to 4 MiB per stream; transport and caller buffers come on top. The object is not fully loaded into temporary storage for this. The storage assignment itself activates no background sync and no
automatic migration of existing data. The separately set up Drive synchronization
remains its own [contract](drive-sync.md).

**For disaster recovery, PostgreSQL including the object catalog, LUMEN_SECRET_KEY and the stored files belong together.** The [server backup](server-recovery.md) saves all of them; the files of S3 and folder targets only for a destination that has them switched on. After a restore of such a snapshot those targets keep their files on the new server and nothing is written to the bucket or folder they came from; [server recovery](server-recovery.md) says when a target comes back as it was instead. For locations that still use the original storage, the encrypted S3 settings come back with the database. Backups omit `.env`. Remount external folders and set `LUMEN_STORAGE_ROOTS` as described in [Disk, SMB or NFS](#disk-smb-or-nfs). Server backup and Storage locations name any unavailable folders after sign-in. Files there cannot be opened until the folders are available again. A backup made by other means must include external folders and buckets, and restoring it needs the same targets, markers and approvals. External object files are not a restic file system folder that can be read on its own; the server provides them based on the database catalog.

## Check

`tests/test_storage.py` checks class changes, existing data, native imports, generated artifacts, rights, missing approvals, quotas, restic lists/byte ranges and append-only. With `.runtime/restic`, a real init/backup/check/restore run is additionally executed. For a disposable S3 service:

```sh
env LUMEN_TEST_S3_URL=http://127.0.0.1:PORT .venv/bin/pytest -q tests/test_storage.py
```

Optionally set `LUMEN_TEST_S3_KEY` and `LUMEN_TEST_S3_SECRET`. The test creates exclusively new `lumen-test-…` buckets; therefore never run it against a productive bucket. Without an S3 test address, these two cases are explicitly skipped. Locally they were checked with Moto 5.2.3 as an S3 emulator; this does not replace a check of a concrete NAS/S3 provider.

## Visibility and usage

Storage purpose and physical target are independent. `files.purpose` distinguishes `user`, `context`, `note_asset` and `task_result`. Only `user` is listed in Drive, its trash/folder counter and as a file in global search. Reader, existing context links and app-related downloads stay reachable through their authorized references. The classification never grants additional access rights to other people's data or projects. Personal app data does not become a shared system pool.

`POST /api/files/{id}/save` creates an independent user copy in the data target and records its origin with `saved_from`. Repeated clicks give the same copy, even if it has already been renamed or moved to the trash. App files cannot be renamed, favorited, moved or restored through Drive. A memory is exported in Lumen Knowledge under **More → Export as Markdown**, without creating an internal file in Drive.

Migration 057 classifies unchanged, unorganized files with an actual `tasks.artifact_id` reference as task results. Note attachments are recognized only by their proven note reference, checksum and deterministic UUID. Files already organized/renamed/favorited and unclear existing data remain user files. In particular, old context files are not guessed by their name. No content is moved or deleted.

In Settings, the usage visible for the signed-in account is shown separately: user files with all versions/trash; app files plus stored knowledge texts (without database metadata); your own external backup blocks. Approvals on individual data remain authoritative. The engine cache is not determined in this account-wide view (`cache=null`); the account-wide usage response returns `limit=0`, while the separate write quotas stay in effect. Local restic volumes cannot be measured in the API container and are explicitly shown as incompletely recorded. Anonymous upload/S3 read buffers are removed automatically on closing; existing engine caches are not deleted while engines are running. The user file quota applies jointly to user and app file blobs including all versions and trash entries, not additionally to PostgreSQL texts. The check stays bound to the respective internal target pool; existing data is not merged. For shared folders, the full usage of the target pool counts.

Rollback: first stop api/worker and return to the last version with storage support. Migration 057 is additive; an old server can read the content that still exists, but would show app files in Drive again. The original origin and the new user copies should not be lost by deleting the columns.

### Historical installed evidence: data separation (2026-10-06)

Version `6b9f60a`: 169 tests passed, 6 optional tests skipped; NAS/S3 and restic round trips executed. API/worker file hashes match the candidate built in isolation. The four existing result files kept ID, checksum, size and storage target. In the authenticated browser they were removed from Files and still readable in their tasks; “Save to Files” produced a separate, readable user copy. Storage usage and the three storage classes were checked in the installed interface. Database and previous images were backed up before the update.


## Storage requirement and encryption (migration 061)

A vault works on the normal storage right away. To give vaults a storage of their
own, choose the target under **Settings → Administration → Storage locations**.
Backups still need an additional volume, NAS or S3 target; a second folder on the
same file system partition as `LUMEN_DATA` is refused for them. Migration 478 only
adds the assignments that are missing; a target chosen before stays, and no file is moved.
Device repositories that have not been initialized can switch to the
new default target at the next restic init, after the previous target has safely confirmed
with 404. Local repositories that already exist stay readable; moving them is not
implemented automatically.

Additional file encryption is **opt-in and off by default** per storage target.
Activate it under **Settings → Administration → Storage locations → Additional file encryption**.
After that, new file blobs are encrypted server-side with AES-256-GCM. For each object,
an HKDF key is derived from `LUMEN_SECRET_KEY` and a random salt. 64-KiB
records bind object identity, order and total length in an authenticated way.
S3 uses the range cache described above of up to 4 MiB per stream. Vaults remain additionally KDBX-
encrypted; restic keeps its own encryption. The outer encryption
is not end-to-end encryption of normal Drive content. PostgreSQL note texts,
metadata and active engine caches are not encrypted by this object layer.
Encrypted host/VM storage is required for that.

Switching it off applies only to new files; objects already encrypted stay
encrypted and readable. The stored object identifier determines the original format even for
interrupted uploads, independent of the current switch.

**Settings → Administration → Storage locations → Encrypt existing files** deliberately takes over old
files. **Vault → Transfer existing vaults** moves previous database
KDBX versions. Every takeover copies, reads back and compares SHA-256 before
the database reference switches atomically. Interrupted takeovers can be repeated.
Old Drive objects are marked for deletion only after a successful switch;
database vault bytes are removed in the same transaction. Old database pages
can continue to take up space until PostgreSQL cleanup.

The server's own disk has no budget, and a new mounted folder is set up without one: the free space, less a
reserve, is the only brake. A new S3 destination is set up with a proposed budget of 100 GiB, because foreign storage can cost
money. A budget can be set or removed for every destination in the UI; an empty field means none. The default
free reserve is a tenth of the disk, at least 2 GiB and at most 10 GiB, and adjustable there too.
An existing server's own disk that still carried the former preset of exactly 100 GiB has no budget after the
update; every other value stays. Warning from 80 % of a set budget; when the limits are reached, writing
pauses. Data already readable stays reachable. S3 offers only budget control, no assured
physical free space measurement. Failing targets never get a local replacement.
Persisted upload reservations count toward a set budget, even after a crash; a
repetition of the same object is safe. Unknown leftover objects are not
deleted on suspicion.

New ordinary file uploads receive a durable
cleanup marker before the object is written. The writing process holds its row lock until
publication; metadata and removal of the marker are committed together.
A write/metadata error leaves the marker behind, even if no blob
exists yet. The cleanup then removes object and budget reservation, never
an already published file. Hash/encryption reservations are kept
until the actual cleanup. Older unassigned reservations are
still not deleted on the basis of their age or file name.

### Resumable Drive transfers: shared staging storage

Uploads that are not yet finished are kept permanently under
`LUMEN_DATA/drive-uploads`. This is an explicit transfer staging storage,
even if the final file target is external; there is no local replacement
for a failed target. Admission reserves the whole file size across
all accounts/devices. Before every chunk, budget and remaining
reservations are checked again against the free space on **this actual
file system**. Admission and the taking of room on the destination are serialized per server/file system.
Independent third-party programs can still consume free space.

- `LUMEN_DRIVE_STAGE_BUDGET_BYTES`: limits the size of all open transfers together. Unset by default: only
  the free space counts.
- `LUMEN_DRIVE_STAGE_RESERVE_BYTES` and `LUMEN_DRIVE_STAGE_RESERVE_PERCENT`: what
  stays free, in bytes and in percent of the actual file system capacity; the larger
  of the two applies.

Without a setting, a tenth of the file system stays free, at least 2 GiB and at most
10 GiB. The same rule applies to every storage destination. `10737418240` bytes with
`10` percent is what destinations and deployments start with and counts as no
setting; a fixed 10 GiB is `10737418240` with `0` percent, a fixed share of 10 percent
is `0` bytes with `10` percent.
The reserve also protects database/engine/logs, provided they use the same file system.
It is independent of the free space of the external target and of its
budget. If there is too little space, the confirmed offset stays unchanged (507);
status, cancel and already readable files stay reachable. Resuming is
possible after space has been freed, cancel/completion release the reservation.
Existing unfinished uploads are not deleted because of new limits. A
crash after writing the file and before confirming the offset can conservatively reserve
more space for a short time; no data is discarded for this.

While a transfer is finished the server holds the file twice, in the staging folder and on the destination.
Where the destination is a disk of the server, a transfer that would leave no room for its own second copy is
refused before its first byte. Finishing a large file reads it several times and has no time limit of its own.
The disk gives the copy its whole room at once, so other transfers and saves go on meanwhile; on a mounted
folder that cannot (some network shares) they wait at most six seconds and then answer "busy". The same holds
for the next save of the same owner, or in the same shared project, until the file is finished. Up to four
transfers are finished at once.

One buffered HTTP upload at a time (further ones receive 503), max. 180 seconds.
Docker logs: 3 × 10 MB per service.

### Docker resources

The Docker package lets the API and worker use all available cores. When they compete for CPU time,
the worker has less weight than the API and database. The worker's memory limit is half the RAM
Docker reports, rounded up to a whole GiB and at least 4 GiB. On 4, 8, 16 and 64 GiB
machines this gives 4, 4, 8 and 32 GiB respectively. The rest is shared by the system, database, API (limit 1 GiB),
Code and other services. Limits reserve no RAM. A small machine can still run out of memory.
The installer and update service calculate the default automatically.
When upgrading from a version with a fixed default, the new limit applies on the second update
or immediately if you run `./lumen start` after the first update.
Explicit `LUMEN_WORKER_MEMORY` and `LUMEN_API_MEMORY` settings in `.env` keep applying.
In `compose.override.yaml`, use `mem_limit` for a custom limit: Compose rejects a `deploy.resources.limits`
block beside the limits the package sets.
A launcher without the calculation falls back to 4 GiB for the worker. The chart has its own settings.

**How many people fit?** A test with 70 simulated users and a nearly empty database
gave the worker four cores and a 10 GiB limit. It used about 5.2 GB at peak.
This measures that workload only. Capacity with full libraries, concurrent media jobs and real
models has yet to be measured.

Local speech output
asks for a worker limit of at least 6 GB; below that Lumen offers no voice and says why.

Lumen's computer (service `code-runtime`) has in Compose 2 GiB of memory and one CPU for all commands together,
adjustable through `LUMEN_CODE_MEMORY` and `LUMEN_CODE_CPUS`. Measured with a simple local page: about
60 MiB per open browser, plus once up to about 300 MiB for the program itself; four at once fit into the
2 GiB. Real web pages can need considerably more. A browser a person operates herself
(`lumen_computer_hand_over`, up to one per task) took about 200 MiB in all (PSS) with a simple page; real sign-in
pages were not measured. If memory runs short, the kernel ends programs in this
service, including those of other tasks.

**Tasks at the same time:** how many tasks the worker runs at once follows from its memory:
2,5 GiB stand beside the runs (worker at rest about 420 MiB, plus 2 GiB for the one image or
speech model), each place needs 256 MiB, at most 32 places. A 4 GiB worker limit gives six places only
when the machine reports more than 4 GiB. A limit of 6 GiB gives 14 places and 10 GiB gives 30.
If the limit is absent or at least as large as the machine's memory, the worker uses half that memory
to calculate the number of places.
`LUMEN_JOB_CONCURRENCY` (in the chart `jobConcurrency`) names a fixed number instead; the worker
reports the applicable one at start (`places=`). Measured with a model substitute without tools:
130 to 150 MiB per run; long conversations and tools need more. The worker holds one
connection to the database open per place (at most 40), each costs it about 13 MiB; with 30 places,
therefore give a limited database 3 GiB. The supplied database accepts 450 connections: API,
worker, queues and helper processes each have a fixed maximum, together 435. A database of your own
likewise needs `max_connections=450`. Engines start at most two
per CPU at once (a start costs a good CPU second), others wait a few seconds.
If all places are taken, what a person has started themselves or by hand
comes first, together with its subtasks, then what Lumen starts on its own initiative
(routines, wakes). In doing so everyone takes turns: the second task of one person comes after the
first of every other, and one person takes at most three quarters of the places (below four places
all). As long as people keep asking, Lumen's own work waits. Tasks
of the same conversation still run one after another, speech recognition and speech output
one at a time each. Background removal, upscaling and restoring run one at a time across the whole server:
a background removal takes about 2 GiB. The
next task waits in the queue and takes no place while doing so. Mask, rotate,
crop and color load no model and do not wait for it. A dictation runs in the API and
can compute alongside the speech recognition of a task. A project output with sound (audio, podcast, dialogue, video) counts from the start
as speech output: it waits in the queue and takes no place while doing so.
The worker takes up new tasks
immediately on the database notification; if it does not arrive, the two-second cycle
takes effect.

**Recovery:** keep database catalog, unchanged `LUMEN_SECRET_KEY` and all
object targets together. The [server backup](server-recovery.md) holds them all
for a destination that has the files of storage locations switched on.
A backup made by other means must include external buckets/NAS and mount them
identically before putting them back into operation. Key rotation without
re-encryption is not supported. After migration/encrypted writes,
no rollback to servers before 061: either use a storage-compatible version
or restore a complete consistent state from before the switch.

## Overview and Lumen setup (12.10.2026)

Settings → Administration → Storage locations shows target cards with state, Lumen usage,
budget and purpose. Physical free storage, limits, encryption,
key rotation and connection check are under “Details and settings”.
Assignment and existing migration remain separately accessible; changes to
defaults move no data and change no pinned device backups.

“Add storage” guides you through storage type, connection, purpose and check.
An error after the target has been created successfully keeps its ID; repetition
continues limits/assignments without creating a target again. If there is no
server response after creation, first reload the overview so as not to
duplicate an unclear outcome by blind repetition.

During setup, the administrator chooses an approved folder or enters the
S3 address and connection details. Only
“Check and add” creates the target.

Acceptance: `tests/test_rust_storage_admin.py` and `scripts/check_storage_browser.cjs`.
