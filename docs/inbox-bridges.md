# Proton in Lumen Inbox · experimental

## Connect an account

Open **Inbox → Set up → Accounts → Add account → Connect Proton**.
You can choose this route directly even with your own domain.
You need a [paid Proton Mail account](https://proton.me/support/bridge-for-linux)
and the right to connect an account. On a prepared server,
**Set up connection** sets up your personal area. You do not have to tell
anyone your Proton address beforehand. There is one area per Lumen account.

1. Choose **Connect mail → Open Proton Mail Bridge**. There, click
   **Start setup**. Sign in in Proton's original window. If Proton wants to
   check that you are human, click the link in that window: **Open in
   browser** appears above it. Complete the check in your own browser, come
   back and continue in the window. Leave all addresses in combined mode.
   Return to Inbox and choose **Check connection**. Inbox determines your
   addresses and takes over the access in the background.
2. Open **Set up sync**, read the note about Carbonate and connect
   the same Proton account. Return to Inbox and check the connection.
   The experimental setup needs both connections.
   Enter passwords and confirmation codes only in the respective sign-in window.
3. Choose the senders you want and the default for new messages.
   When you reply, Inbox picks the matching active address from To and Cc.
   If the assignment stays unclear, you choose it yourself before sending.
4. Check the details and confirm that they are saved. If you wish, Inbox
   then takes you to the protected offline copy on this device.

The operator can read decrypted content on the server. Existing
mailbox rights, rules and the settings for Lumen continue to apply. The
recipient search uses contact data. The server sync and the local
offline copy for messages are separate. Contacts are updated in the opened
address book. The calendar uses the existing
calendar view and the confirmation before changes.

On a connection error, start at **Accounts → Check connection**.
If the sign-in has expired, choose **Manage Proton** and renew the affected
connection. On a conflict, compare both versions. If the
confirmation for a write operation is missing, check the current version at
Proton first before you repeat it.

## Operator · provide capacity once

- Provide a stock of separate service pairs. Each pair consists of a
  Mail Bridge in [combined mode](https://proton.me/support/difference-combined-addresses-mode-split-addresses-mode)
  and [Carbonate](https://github.com/develonrails/carbonate) with separate
  volumes. Carbonate uses private Proton interfaces. Check a
  new version first with a test account, including calendar and contacts.
- Only the server talks to the internal services. Both require their own
  access certificates for the pair. Port 8443 serves the sign-in, 9930 and
  4650 serve mail access and 8444 the DAV sync. Do not publish these
  ports. Lumen's HTTPS entry point must support WebSockets.
- API and worker use the same protected folder
  `$LUMEN_DATA/inbox-bridges`. The operator file `pool.json` is a list
  of the entries created by operations, with `id` (UUID), `mail` and `dav`
  (internal service names), `ca` (PEM) and `client` (client certificate and
  private key in PEM). The file contains secrets. Keep it readable only for
  the service (0600), replace it atomically, back it up separately and
  renew certificates before they expire. Do not enter any people or addresses.
- The first confirmed setup binds the pair to the signed-in person.
  Inbox manages the targets and the encrypted file `assignments`.
  Back this up together with the keys, the database and the service volumes.
  Never edit it by hand. When the stock is full, add more empty
  pairs. Assigned pairs stay reserved, even after an abort
  or after the account has been disconnected. No reassignment of volumes that have been written to.
- The earlier manual pilot configuration is not read in. Before a
  switch, check existing bindings. The automatic setup requires
  an empty stock or pairs that are already managed this way.

A response is limited to at most 4 MiB and 1.000 DAV entries, and to
100 KiB per contact. Check the size of the address book before connecting.

## One-time setup for server updates

The management is optional. An externally operated bridge can continue to be
used through the compatible protocol access. The
operator then updates the service. Each person does their own sign-in.
A package from the channel does not add any accounts or services.

For the management, the update service and the server must already be installed, and the first signed version that
names both image roles has to name the images the services already run; the update service refuses it where
they differ. Use a separate signed channel. Public releases omit these images because update services
through 2026.12.9 reject the first release that adds them. First upgrade those installations
to a newer update service with a release that still omits both images.
Separate services with their own storage are required per person. Do not allow
independent self-updates in the service. Include the key ring and all
persistent service files in the backup. Mount existing, separately
backed-up certificates and profiles read-only. The private targets
and the encryption to the server remain unchanged.

With Docker, the services stay in the existing `compose.override.yaml`.
Each service needs a healthcheck, the label `org.lumen.bridge` with the value
`proton_mail` or `proton_dav`, and the image from
`${LUMEN_PROTON_MAIL_IMAGE}` or `${LUMEN_PROTON_DAV_IMAGE}`.
In the installation directory, use exactly one writable
bind mount from `./bridges/<Compose service name>` per service, without symlinks. The
target directories in the container depend on the image used. Additional
persistent write locations or locally built services block the update.
The update requires that the operating state of both services
can be fully restored from these directories.

## Provide a new version

The normal package command `deploy/container_release.py` additionally receives
`--bridges-file bridges.json`. The file contains only public package data.
The example values are for illustration. Both images come from
the same registry area as the API.

```json
{
  "proton_mail": {
    "image": "registry.example/lumen/mail@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "version": "3.1.0", "protocol": 1, "storage": 1
  },
  "proton_dav": {
    "image": "registry.example/lumen/dav@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "version": "1.0.0", "protocol": 1, "storage": 1
  }
}
```

With the same protocol and data format, replace only the affected version and
the digest, increase the delivery number and sign as usual.
`protocol` 1 stands for the mail or DAV contract described here.
`storage` states, per service, that the stored data is readable in both
directions. The publisher must check this before signing, with a copy of the old
state, also in the reverse direction. A new or unknown format
requires its own migration. Version numbers alone do not prove this.
The cluster operator takes the same data into the controlled
release offer. Docker and cluster use the same restic code in the
Lumen updater. In the cluster, each service needs its own backup volume
with a separately kept password. The cluster guide describes the
setup and the restore onto an empty volume. The switch
does not require a snapshot function of any particular storage provider.

The update service signs in to no mailbox. When a switch changes one of the two images, it waits until the services
are ready (their healthchecks); a switch that leaves both alone does not wait for them. A cluster operator's own release
tooling can still compare the check value of `lumen-backend update-probe bridges` (active accounts, stored senders and
target identifiers, 180 seconds) before and after.
Whenever Docker restores the backup, it first keeps the newer data directory separately under
`updater/bridges.failed-*`.
It may contain sign-in information. Treat access and retention period like
those of the original service files. If access stays closed,
check the stored assignments, reachability, storage and backup.
Open only after a confirmed restore.

## Acceptance of a new version

Lumen depends on the protocols. Neither the version number nor file paths
of the bridge or texts of its interface control the program flow. With
unchanged contracts, replacing the affected service is enough.

1. Keep version state, key ring, service state, profile and target configuration
   backed up and ready. First check the new version in an isolated
   instance with its own test account. Do not start a second instance with the
   same writable service state.
2. Keep stable gateways, profile and target identifiers. Adjust changed internal
   ports, certificates or sign-in pages at the gateway. Keep the
   published DAV entry points where possible. Changed targets
   or a different bound calendar path may require a new setup.
   Check new senders in the profile and then select them in Inbox.
3. **Check connection** uses the stored credentials. It checks the
   folder list, SMTP sign-in, calendar discovery and retrieval of the address book.
   It does not send a message and does not change any event or contact.
   A success does not yet prove write access.
4. With test data, check the inbox, a reply per address and the actual sender.
   Create, change and remove an event and a contact in both directions.
   Two simultaneous changes must not
   silently overwrite each other. The other side must reject stale ETags.
   Also check two changes within the same second.
   Lumen additionally compares the card content before writing. This
   does not replace an atomic version check on the other side.
5. Sign out and reconnect, check the separation between two people,
   open the offline copy and repeat the test with the PC switched off.
   Only then adopt the update in stages. On an error, stop the
   switch and restore the backed-up version together with the matching service state.
   Check the remote state before further write attempts.

For local repetition, in the server source tree,
`cargo test --manifest-path rust/Cargo.toml --lib inbox_bridge` and
`cargo test --manifest-path rust/Cargo.toml --lib calendar_dav::contacts` serve this purpose.
In the web directory, `npm run test:inbox-setup` and the browser case
`tests/inbox-bridge.browser.js` check the setup with synthetic data.
