# lumen-outpost – outpost

A small Lumen program for a site in another network. It opens an outgoing
HTTPS connection to your Lumen Server by itself; no port is opened at the site. Through it, Lumen reaches
the systems there with the same lines and limits as directly: read with an approved task or
a read access, change only with the permission for exactly this plan.

The outpost only runs what the server sends and checks for itself: a changing line only together
with the plan that somebody has permitted, and only if the hash of the plan matches exactly these steps.
A text that a command reads on its input is taken from that plan. For a plan with such a text the program must be
from your server's current version; an older one refuses its changing lines.
This catches mistakes of the server; whoever controls the server also controls the outpost. It stores
nothing but its own keys. If you revoke it in Lumen, the server no longer accepts it and
it exits; a command that is running at that moment is not cancelled. The token is its access: whoever has
it receives its tasks. Keep the folder secret.

## Where the program comes from

One file per architecture, statically built, without installation. It is in the image of the Code runtime of your
Lumen Server under `/usr/local/lib/lumen/outpost/x86_64/lumen-outpost` (or `aarch64`); copy it from
there to the site. The licence notices of the included libraries are in the same image under
`/app/licenses/outpost`. From the source code, you build it with
`cargo build --release --locked --manifest-path rust/outpost/Cargo.toml`.

## Setting up

Requirement on the computer at the site: Linux (x86_64 or aarch64), OpenSSH client (`ssh`, `ssh-keygen`),
outgoing HTTPS to the Lumen Server and SSH to the systems.

1. In Lumen: Infrastructure → Rules → Outposts → “Add outpost”. Lumen shows the content
   of `outpost.json` and the key `token` once.
2. At the site, as an account of its own without special rights:

   ```sh
   install -d -m 700 ~/.lumen-outpost
   # create outpost.json and token with the content from Lumen, both readable only by this account:
   chmod 600 ~/.lumen-outpost/outpost.json ~/.lumen-outpost/token
   ./lumen-outpost ~/.lumen-outpost
   ```

   On the first start, the program creates its SSH key `id_ed25519` and reports in. Lumen then shows
   “connected” and the public key under Outposts.
3. Enter the public key on every system at the site for the SSH account for Lumen
   (`~/.ssh/authorized_keys`), as Lumen shows it when you add the system.
4. Run it permanently, for example as a systemd service of the account with `Restart=on-failure` and
   `RestartPreventExitStatus=3` (revoked: do not restart).

## Revoking

In Lumen, “Revoke”: the server no longer accepts the key immediately, and the program exits with
code 3. Then remove the public key from the systems and delete the folder.
