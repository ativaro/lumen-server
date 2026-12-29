# Server backup and recovery

Use **Settings → Administration → Server backup** in a browser as an administrator.
The Docker package needs its local update service. If this page says the server
cannot back itself up, keep using your existing backup procedure. This includes Kubernetes and source-only Compose installations without the service.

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
Back up external folders and buckets separately and preserve access to them.
Check the list of gaps for each snapshot. A successful test cannot recover
a file that was missing or already damaged on the original server.

## Restore on an empty server

1. Turn off the original server. Install the latest signed Docker package on the replacement using `install.sh`. Leave space for the files and database. Keep the new server empty. Lumen moves any existing files in the destination folders into a local `.before-restore/` subfolder, excludes it from backups and puts the files back if recovery is cancelled. Lumen can migrate a signed snapshot with an older database schema. If the snapshot needs a newer schema, update the new server first, without creating an account, because a server with an account is no longer empty. Running the install command again keeps the installed version. Use the host commands `sudo /srv/lumen/lumen updates check`, then `updates download`, then `updates install`, one at a time. Each one waits until its step is done; `install` takes the downloaded version. `sudo /srv/lumen/lumen link` prints the setup link again. Your own settings in `.env` and `compose.override.yaml` do not come back: note them beforehand and enter them again afterwards.
2. Open its setup link and select **Restore from a backup** before creating an account. Load the JSON file or enter the values from the printed sheet, including the complete folder path. Check the destination before contacting it.
3. Select a snapshot by its database date, size, version and missing items. Read the warnings and choose **Restore now**. Changes after that date will be missing. Once accepted, recovery continues if you close the browser. The server is unavailable while it checks and opens the restored data.
4. Sign in. Passwords, recovery codes and devices are those from the time of the backup: a password changed later does not work, and a device removed later is back. Recovery codes without an expiry date stay valid, so that nobody locks themselves out. Temporary recovery codes, open invitations, pairing requests and rescue sheet grants end. If the new server has another address than the old one, it keeps its own certificate authority: browsers and phones that trusted the old one have to trust the new one, and Lumen Desktop, which received the old certificate with its link, is disconnected there (it offers **Disconnect on this desktop only**) and connected again with a new link. Review paired devices and remove any that should no longer have access. Check external storage and mobile notifications. A stored main address comes back too: if it no longer leads to this server, choose the address you are using under **Settings → Administration → Server addresses**. Review scheduled messages, routines and automations before enabling them again. Check the delivery of any message that was in progress before sending it again.
5. Return to **Server backup → Add destination** and reconnect the existing destination with the sheet. Choose **Check snapshots**. Review the count, the oldest snapshot and any damaged snapshots, which are kept. Set the schedule and confirm the retention period before connecting. Lumen writes, reads and deletes a test object before it takes the access. After the first successful restore test, older unprotected snapshots can be deleted. Check the next backup and keep a current sheet.

To restore a backup in the previous format without a recovery sheet, use that version’s program, which remains available on GitHub.
