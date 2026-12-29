# Keeping access to your account

Four ways, all without Lumen Desktop.

## Change your password

**Settings → Sign-in and security → Password**: enter the current and the new password
(at least 14 characters). Your own browser stays signed in. Other browsers and iPhones are
signed out, **every recovery code ends** (create a new one afterwards, so that nobody
keeps a way back in with an old one), and a computer that was asked for but not yet
confirmed is refused. Paired computers stay connected, with their open app windows (they
hang on their pairing, not on the password; disconnect them under **Devices**). The second
factor and the Vault stay as they are: the Vault has its own master passphrase.

## Recovery code

**Settings → Sign-in and security → Recovery code** creates a code with your password,
with or without a second factor; with one it also asks for a code from your authenticator
app (or one of your recovery codes), because a recovery code stands in for that factor.
Keep the new code apart from your password. It is shown only once. A recovery code used
to confirm this step is spent. All other unused codes stay valid.

If you forget your password, choose **Recover access** on the sign-in page and enter your
email address, a new password and one code. This signs you out everywhere, disconnects all
devices, switches off the second factor and ends all recovery codes. The Vault keeps its
own passphrase.

## No password and no code: a link from the administration

An administrator opens **Settings → Administration → People and roles** and chooses
**Link for a new password** on the person's row. Whoever has the link gets into that account,
so it goes to the person alone. It is shown once, works once and for one hour; a newer link
replaces the open one. An open link also ends when the administrator who made it is locked,
loses the role or sets a new password. The person opens it, enters their email address and a
new password, with the same effect as a recovery code.

The person gets a notification and finds the entry under **Settings → Sign-in and security →
Your sign-in log**, with who made the link and when. The change log under **People and
roles** keeps it too. Administrators change their own password under **Password** above.

## Locking and unlocking an account

On the same page **Lock** ends the person's sessions; the person can no longer sign in. Data and
sharing settings stay. Invitations they created that nobody has used yet end when they are locked
or lose the role. **Unlock** on the same row lets the person in again with the same role.
Sessions, connected devices, push registrations, unconfirmed computers and an open link for a
new password do not come back: the person signs in again, or an administrator creates a link for
a new password, and connects devices anew. Everything else that was set up works again: routines
and other automatic jobs run again. A scheduled mail that was confirmed in the browser and has not
gone out is sent, at once where its time has passed; one confirmed on the iPhone or in Lumen
Desktop goes back to the drafts, and the person confirms it again. The change log names who locked
and who unlocked.

## Nobody can sign in: a command on the server

Whoever operates the server creates a link with which the person sets a new password.
The command shows and sets no password. The link works once and for one hour; a newer
link replaces the earlier one. Without an email address it is meant for the only
administrator. Using the link has the same effect as a recovery code.

Installed with the one command (folder `/srv/lumen`):

```sh
sudo /srv/lumen/lumen password-link
sudo /srv/lumen/lumen password-link name@example.org
```

From the source tree use `./lumen password-link`. Add `--directory` if your data folder is
not the default one.

Kubernetes (for the release name `lumen` in the namespace `lumen-test`; put in your own):

```sh
kubectl --namespace lumen-test exec lumen-app-0 -c api -- \
  /usr/local/bin/lumen-backend password-link name@example.org
```

Open the printed link in a browser, enter the email address and the new password.
A locked account gets no link.

If you get “Unknown command” or a usage line instead of a link, the installed version is
older than this command. Update it first, without signing in, on the server.
Run one command at a time. After each step, repeat `updates status` until `busy` is
`false` and check that the step succeeded. Replace `NUMBER` with the
sequence in `downloaded` for the version you want.

```sh
sudo /srv/lumen/lumen updates check
sudo /srv/lumen/lumen updates status
sudo /srv/lumen/lumen updates download
sudo /srv/lumen/lumen updates status
sudo /srv/lumen/lumen updates install --sequence NUMBER
sudo /srv/lumen/lumen updates status
```

See [host commands](server-updates.md). If you still get “Unknown command” afterwards (an
update service from v2026.12.1 cannot renew itself), run the install command from the
README once more on the server; it leaves data and keys alone. On Kubernetes, update
through your release management.
