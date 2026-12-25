# Lumen Backups

The backup view manages the encrypted device backups of the signed-in account that are
stored on Lumen Server. A full backup of the server operation
is a different process: see [server recovery](server-recovery.md).

## Finding and restoring snapshots

Months, device search, marks, check status and server-side page navigation
keep even large catalogues usable. The details always belong to the selected
visible snapshot. Times and month boundaries use UTC; the display
of numbers and date names follows the chosen Lumen language.

The source device or an authorised restore device reports the catalogue after backups, checks and when the
list of snapshots is opened in the local backup area of Lumen System. Only the snapshot ID, the time and,
if present in the restic snapshot, the data size and file count are reported. File paths, contents,
tags, host names and backup keys are not part of the catalogue. Older clients
remain usable; without a catalogue, the view shows the existing device snapshots
and explains how to report the details with an updated client.
The report records which device supplied the catalogue.
A catalogue failure does not make a successful encrypted backup invalid.

The restore assistant leads through source, target device, intended selection and access.
The actual selection of content and the restore happen in the local
backup area of the target device (today Lumen System; older clients call it
Vault). The personal password vault is separate from this. For another device, the user explicitly confirms
a one-hour, read-only grant for the **entire device backup**. Selecting
a snapshot in the overview does not narrow this existing repository access.
The web view receives no access tokens. A grant does not appear as a
completed restore; actual runs are reported by the executing device.
The local restore creates a new subfolder and overwrites no originals.
A running report that is more than 15 minutes old appears as “No recent
status report”, not as a confirmed abort. A full check through a
restore grant updates the check time of the checked source.

## Storage, marks and retention

Object storage is recorded through its backup object catalogue. With the previous
rest server, the configuration and the five blob types are counted through its REST v2 API
without decrypting any data. At most two such scans run per
API process; lists and total duration are limited. For sources that cannot be read
completely, the interface shows a partial figure or an error, not an invented
zero usage. The display measures stored encrypted file bytes, not the
file system block reserve. The limit applies per device, not as a shared storage pool.

Marks and your own names are kept when a snapshot is reported again.
The clean-up preview calculates daily, weekly and monthly retention points,
keeps important snapshots and the newest snapshot, and names the remaining candidates.
It deletes nothing and activates no automatic deletion schedule. Blocks that are
used in common prevent a reliable forecast of the space freed from snapshot sizes alone.
The existing append-only protection stays fully in place.

## Interfaces

All web write accesses use the existing session, origin and
CSRF checks. All read and write requests are restricted to your own account.

| Interface | Permission and behaviour |
| --- | --- |
| `POST /bridge/backup-catalogue` | Paired source device with `backup`; at most 500 metadata records, no foreign fields |
| `GET /api/backups/catalogue` | Your own snapshots, filters and limited pages; no tokens |
| `GET /api/backups/overview` | Your own devices, months, known storage values and reported runs |
| `GET /api/backups/{device}/usage` | Storage scan only for a device of your own |
| `POST /api/backups/{device}/snapshots/{snapshot}/mark` | Mark and name of one of your own snapshots |
| `GET /api/backups/{device}/retention-preview` | Calculation only, no saving or deleting |
| `POST /api/backups/{source}/recovery` | Existing one-hour restore grant for a target device of your own |
| `POST /bridge/backup-recovery/{grant}/catalogue` | Only the target device of a valid grant adds to the catalogue of the lost source |
| `POST /bridge/backup-recovery/{grant}/status` | Only the authorised target device of a valid grant reports check/restore |

Migration 146 adds the catalogue and run history additively. Existing encrypted
repositories, device assignments and access rights are not migrated.

The restic JSON and the REST v2 list format follow the
[restic scripting documentation](https://restic.readthedocs.io/en/stable/075_scripting.html)
and the [REST reference](https://restic.readthedocs.io/en/stable/100_references.html#rest-backend).

Full checks receive a check boundary set by the server before the actual read run.
Only snapshots known up to then get a check time after success;
snapshots reported in parallel stay unchecked. Old clients keep reporting
the general device status but assign no new check times in the catalogue.
