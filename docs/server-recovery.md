# Server backup and recovery

Use **Settings → Administration → Server backup** in a browser as an administrator.
Server backups require the update service. The Docker package and the packaged
[Helm chart](server-updates.md#cluster-with-the-update-service) include it. The source
chart leaves it off by default. Without the service, keep your existing backup procedure.

If the update service in a cluster is not responding, try again in a few minutes.
If that does not help, whoever looks after your cluster has to check.

In a cluster, use the same destinations, schedule, storage location switch and recovery sheets.
You can start a backup now or cancel one in progress. If the namespace quota or space on the
application node is too tight, Lumen waits 15 minutes before retrying a pending backup.
If the device backup store is on a different node or unavailable, the page reports the failure
and still shows when the backup is overdue. A restore test interrupted by a service restart
counts as failed and waits an hour before retrying. Updates interrupt a running backup.
Only the completion record in the repository counts as success.

To recover a cluster backup, install Lumen on a fresh Docker host and use the recovery
sheet on the setup page. Restoring into Kubernetes is not supported. If the old server
stopped during a repository check or cleanup, its lock may still be active. Try again
in half an hour. Lumen clears stale locks automatically.

**Before updating a source Compose installation**, check your timers. The new source tree no longer contains `deploy/recovery.py`. Replace timers that call it before you update. Keep a separate copy of the old program with its matching version and dependencies for existing backups. Verify that your replacement makes a copy and can restore it.

## Make a second copy

1. Choose **Add destination**. Use an S3 bucket outside the server. Your provider lists the endpoint, bucket name and region in the bucket settings. Create an access key with permission to read, write and delete objects in the selected folder and to list the whole bucket. With a list right limited to the folder, some storage services do not say that a deleted file is gone, and Lumen then refuses the access. Use HTTPS if possible. HTTP leaves the connection unprotected even though the backup is encrypted.
2. Select **Check connection**. Lumen writes, reads and deletes a test object. Give the destination a name and choose when to back up. The defaults are 03:00 in the displayed time zone, 30 days of retention and a warning after 36 hours without a complete copy.
3. Save. With the schedule enabled, the first backup starts immediately. Each new destination gets its own folder. Use **Back up now** for an extra copy.
4. Download the recovery sheet or print it. Keep one for each destination. **Anyone with this sheet can read everything. Keep it away from the server.** The file includes the S3 credentials and the recovery key. If you lose it while the server is working, get another copy here. After a loss of both the key and the server, resetting a password cannot recover the data.
5. Check the latest snapshot, the last restore test and the next backup. A weekly test reads part of the repository and restores the database into a temporary database. The last verified complete copy is protected. Pausing or removing a destination leaves the remote copies in place.

To rotate the credentials of a configured destination, choose **Change access**. Enter the new access key and secret for the same repository. Lumen keeps the schedule and test results. Print a new sheet and store it separately.

The backup covers accounts, the database, service keys, local files and the
local device backup store. A working copy can change during a backup.

The files in your storage locations (S3 buckets and mounted folders, the device
backups kept there included) come along only for a destination that has
**Include files from storage locations** switched on. Files that a restore has
brought onto the server are part of its own data and always come along. The page
shows the switch where there are storage locations. It is ticked while you add or
connect a destination, it is off for every destination you set up before the
switch existed, and you can change it whenever no backup is running. While it is
off, Lumen reads nothing from these locations, the gaps name each one that holds
something, and as with every gap Lumen removes no old snapshots at that
destination. With it on, the destination needs room for these files; a
destination that runs full makes the whole backup fail, and switching it off
frees nothing that is already stored. Then make more room at your provider, or
add a destination with more space.

With the switch on, the server reads these files for the update service, which
saves them in the same repository in portions. A backup reads them for about
twelve hours at most and then completes the snapshot; the next one goes on where
it stopped, and so does one that was interrupted. A storage location that is not
all there yet, or that stopped answering on the way, is listed as a gap as a
whole, and a restore of that snapshot leaves it where it is. The
update service needs free disk space for one portion, 5 GiB by default; set
`LUMEN_BACKUP_WORK_BYTES` in `.env` to change it. With less free it works in
smaller portions, of at least 256 MiB. A larger file goes into the repository as
it is read. Deleting in Lumen does not wait for this. Files you
delete stay in the repository: retention does not remove them yet.

Check the list of gaps for each snapshot. It names a storage location that was
not included, did not answer or is not all there yet, and files that were
missing or damaged. A successful test cannot
recover a file that was missing or already damaged on the original server. Where
the repository no longer gives back a file of storage locations that a snapshot
should hold, the restore stops before it changes anything and names it.

The APNs configuration for mobile notifications and the Proton services are not
part of a backup. Set them up again after restoring.

## Restore on an empty server

1. Turn off the original server. Install the latest signed Docker package on the replacement using `install.sh`. Leave space for the database and the files, those of your storage locations included if the snapshot holds them. A location whose files it does not hold stays as it was and still needs its bucket or folder. Where only the files of storage locations do not fit, Lumen restores everything else and leaves those locations as they were too. Their files stay in the backup; to get them onto the server, restore again into an empty installation with enough space. Keep the new server empty. Lumen moves any existing files in the destination folders into a local `.before-restore/` subfolder, excludes it from backups and puts the files back if recovery is cancelled. Lumen can migrate a signed snapshot with an older database schema. If the snapshot needs a newer schema, update the new server first, without creating an account, because a server with an account is no longer empty. Running the install command again keeps the installed version. Use the host commands `sudo /srv/lumen/lumen updates check`, then `updates download`, then `updates install`, one at a time. Each one waits until its step is done; `install` takes the downloaded version. `sudo /srv/lumen/lumen link` prints the setup link again. Backups omit `.env` and `compose.override.yaml`, so record your settings before the move and reapply them on the new server. For locations that still use the original storage, restore the folder mounts and set `LUMEN_STORAGE_ROOTS` for NAS folders or `LUMEN_STORAGE_S3_ORIGINS` for buckets in the new `.env`.
2. Open its setup link and select **Restore from a backup** before creating an account. Load the JSON file or enter the values from the printed sheet, including the complete folder path. Check the destination before contacting it.
3. Select a snapshot by its database date, size, version and missing items. Read the warnings and choose **Restore now**. Changes after that date will be missing. Once accepted, recovery continues if you close the browser. The server is unavailable while it checks and opens the restored data.
4. Sign in. Passwords, recovery codes and devices are those from the time of the backup: a password changed later does not work, and a device removed later is back. Recovery codes without an expiry date stay valid, so that nobody locks themselves out. Temporary recovery codes, open invitations, pairing requests and rescue sheet grants end. If the new server has another address than the old one, it keeps its own certificate authority: browsers and phones that trusted the old one have to trust the new one, and Lumen Desktop, which received the old certificate with its link, is disconnected there (it offers **Disconnect on this desktop only**) and connected again with a new link. Review paired devices and remove any that should no longer have access. The files of your storage locations come back onto the new server. Each of these locations keeps its kind and stored access, but its files now lie in the server data (`app/held/`), and nothing is written to the old bucket or folder. Paired devices go on backing up to it. A vault that used it goes on using it. There is no way yet to move the files back. A snapshot made by an earlier version has no such files, and neither has a snapshot that lists a storage location as not included: such a location comes back as before and needs its bucket or folder. Set up APNs and Proton again. A stored main address comes back too: if it no longer leads to this server, choose the address you are using under **Settings → Administration → Server addresses**. Review scheduled messages, routines and automations before enabling them again. Check the delivery of any message that was in progress before sending it again.
5. Return to **Server backup → Add destination** and reconnect the existing destination with the sheet. Choose **Check snapshots**. Review the count, the oldest snapshot and any damaged snapshots, which are kept. Set the schedule and confirm the retention period before connecting. Lumen writes, reads and deletes a test object before it takes the access. After the first successful restore test, older unprotected snapshots can be deleted. Check the next backup and keep a current sheet.

To restore a backup in the previous format without a recovery sheet, use that version’s program, which remains available on GitHub.
