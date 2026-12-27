# Back up and restore the whole server

The encrypted desktop backups are one part of the server data. For a
total loss you additionally need PostgreSQL, result files, application keys,
device access, the separate `service-keys` store and the TLS identity. The OpenCode program that Lumen downloaded
into `code-runtime/engine/` is left out of the bundle: after a restore Lumen downloads it again.
For source code/Compose installations, `deploy/recovery.py` creates a
consistent bundle and backs it up with restic. The restic key must be kept
independently of the server; the application keys are exclusively in the
encrypted bundle or in `.env` and the private key volume
of the running server. A copy of `.env` alone does not contain all service keys.

This recovery path requires the matching source checkout, its Compose project
and Git revision as well as Python 3 and restic on the host. It is not a
tool inside the source-free container package. With an installation through
the one-line command, do not simply run it in the package folder: there are neither
Git sources nor the expected Compose volumes there. Their private instance folder,
PostgreSQL export, service keys and external targets need an operator
restore path checked for this. [Container operation](../deploy/container/README.md).


## Connect your own backup device to the settings

Under **Settings → Administration → Server backup**, server administrators see the
last reported success of the full backup and the next scheduled time. A separately
set up database backup has its own line. **Back up now** requests, after
confirmation, the same full backup that also runs on the device according to the schedule.
A missing report means that Lumen does not yet know the result.

1. On your own Linux backup device, use the existing encrypted
   full backup as a systemd user service (type `oneshot`, without
   `RemainAfterExit`). On error it must end with an error code and back up to
   your own device. The associated calendar timer has the same
   base name. Target, access, schedule and scope are set up on this
   service. Before connecting, check a snapshot there and keep a separate
   copy of the restic password. The update rollback path on the server disk
   and the backup of a single desktop are not a full backup on
   your own device.
2. Create a separate exchange folder on the backup device, for example
   `/srv/lumen-sicherungsstand`, with the subfolder `requests` in it. Both are
   on the same file system. Give the backup service write permission on both.
   Give the server API only read permission on the exchange folder and write permission on
   `requests`. With a network drive, take into account the actual service UIDs and
   the permissions on the device. Provide only this pair of folders.
   Repository, keys and user bus stay on the backup device.
3. On this device, permanently start the Linux file `lumen-backend` that belongs to
   the server version (in the API image under `/usr/local/bin/lumen-backend`, matching the
   architecture and system libraries of the device) with the account of the backup service,
   for example as a
   systemd user service with `Restart=on-failure`. The first name after the
   folder appears on the page. After that come the base names of the existing
   services without `.service`. The last service is optional.

   ```sh
   lumen-backend backup-device /srv/lumen-sicherungsstand "My backup device" server-vollsicherung server-datenbanksicherung
   ```

4. Mount the shared folder in the API container, e.g. under
   `/run/lumen-server-backup`, readable, and its subfolder `requests`
   writable there. In the API, set `LUMEN_SERVER_BACKUP_CONTROL` to
   `/run/lumen-server-backup`. For Compose, bind mounts in
   your own override file are suitable, for Kubernetes a volume provided by the device
   with these two mounts. Each server needs its own
   exchange folder and the associated backup services.
5. In the settings, compare the device name and the last success with the service
   on the device. Change the schedule there on the existing timer.
   For a failed backup, the cause is in the journal of this
   service. If the device was switched off, it no longer executes a pending
   manual request that is more than 90 seconds old.

### If the server is lost

The copy on the backup device and the separately kept emergency key
are usable even if the web interface has failed. For
source code Compose, the restore command shown below applies. With a
container package or cluster, the operator's rollback path belonging to the backup format
is required. For this, provide an empty replacement server and new volumes.
A cluster restore test that removes its test namespace
afterwards does not produce a replacement server for operation. Only
after checking the contents and switching off the old instance, move the address.

## Source code Compose

On the Docker host of the matching source installation with restic installed:

```sh
python3 deploy/recovery.py --repository /mnt/second-disk/lumen-recovery --password-file /private/recovery-password backup --init
```

`--init` only when creating it for the first time. Afterwards use the same command without `--init`.
Restic also supports a second network/object target. Credentials
belong in the restic environment variables intended for them, not in URLs.
The password file needs mode 0600. It is neither backed up with it nor printed.

The backup does not wait for tasks that are running in an unclear state, but requires them
to be finished or deliberately paused. During the local snapshot, web,
worker, Code computer, API and backup inbox are briefly stopped. After that they start
again while the consistent bundle is uploaded encrypted. Temporary plaintext files
are only in the private working directory and are removed even on errors.

On a fresh Docker host with a copy of this restore tool:

```sh
python3 recovery.py --repository /mnt/second-disk/lumen-recovery --password-file /private/recovery-password restore --destination /srv/lumen-restored --project lumen-restored
```

The target folder must be empty or new. Before fetching, the tool checks that the Docker host contains neither containers (including stopped ones) nor volumes. A new project name alone is not enough. Existing data
is never overwritten or deleted. The hash check takes place before the adoption.
The source version contained in the bundle is built; the database is restored into
empty volumes. The application stays stopped at first. Check the
restored `.env` and switch off the old instance before the replacement system
starts under the same address:

```sh
cd /srv/lumen-restored
docker compose up -d --wait
```

With the same address and restored TLS identity, paired
devices keep their access. With a different address, deliberate reconnection is necessary.
With the recovery key, administrators have access to the entire
server state. Personal KDBX/restic contents additionally remain encrypted with their
separate vault/backup keys.

This tool is run on the Docker host. The web service does not get a
Docker socket for it. The existing [host operations assistant](host-console.md) is its own
operator path with its prerequisites; the web app does not get a
Docker socket through it. The commands shown here are not an automatic restore
of every arbitrary container/Kubernetes setup.


Storage update 061: new vault ciphertext goes to the storage assigned to vaults (since update 478 the
normal storage unless another target was chosen); old database ciphertext remains readable until verified migration. Opt-in encrypted file objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and all external targets; external targets are
not copied by the existing server recovery bundle. Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
