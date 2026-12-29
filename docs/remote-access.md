# Open Lumen away from home

At home, open **Settings → Administration → Away from home** over HTTPS.
An HTTP-only installation cannot use this feature. You need the update service and administrator
access to Lumen. Keep this page open while connecting
or disconnecting. It updates the list of server addresses. If you leave early, open it again.

Tailscale and NetBird connect your phone to Lumen over a private network. You only need one service.
Both start switched off. You can also use both. Each registers a separate device
in your private network. Leave your router as it is. Keep your home address bookmarked.

## Tailscale

1. [Install Tailscale](https://tailscale.com/download) on your phone and create an account or sign in.
2. Enable [MagicDNS and HTTPS](https://login.tailscale.com/admin/dns). The certificate makes the device name public.
3. Create a [single-use auth key](https://login.tailscale.com/admin/settings/keys) for a persistent device, paste it in Lumen and switch on. To keep the device signed in, you can [disable key expiry](https://tailscale.com/docs/features/access-control/key-expiry) for it in the [device list](https://login.tailscale.com/admin/machines).

## NetBird

1. [Install NetBird](https://netbird.io/download) on your phone and create an account or sign in. For a self-hosted server, choose that server in the app instead of creating a NetBird account, then select that option in Lumen and enter the same HTTPS management address.
2. Create a single-use [setup key](https://app.netbird.io/setup-keys) in your dashboard, paste it in Lumen and switch on.
3. If Lumen offers its root certificate, follow the device setup link at home to trust it on your phone. With a public certificate, point your own domain at the new device in [NetBird DNS](https://docs.netbird.io/manage/dns/custom-zones). Use the port in the link.

## On the phone

Connect the matching network app and open the link or scan the QR code. The code contains only the
server address. Sign in to Lumen as usual. Passkeys registered for a different domain may require
another sign-in method. Access rules in Lumen still apply.

If the page does not load, check that the phone can reach the new device on the port in the link
(443 if omitted) and that its name resolves in the private network. Never bypass a certificate warning.
A connected device status alone cannot verify DNS, permissions or trust on the phone. This route
only carries web traffic. Meeting audio and video use separate ports.

After a restart or an outage, Lumen keeps trying to reconnect. If it stays offline or the device
name has changed, switch the connection off and back on from home. Create a new key if the provider
rejects the sign-in. If Tailscale cannot serve HTTPS, check the [HTTPS setting](https://login.tailscale.com/admin/dns)
and try again with the existing sign-in.

Use the home address to switch a connection off. This stops its containers and removes only an
address added by this connection. A manually added address stays. Switching on again reuses the
device identity. To change accounts, switch off, remove the connection in Lumen and delete the
old device in the provider dashboard. A fresh installation restored from a server backup has no
private devices. Check the restored address list and remove any old names you no longer use.

## Operation

The update service fetches the original client by digest when needed after activation. The size is
the compressed image size for the server architecture. A new Lumen release can change the digest.
The running client stays in place until the replacement image is available. Before opening an
older release without this page, the update service switches off both connections and keeps their
sign-ins. Use your home address to reach that release.
The service keeps each device identity under its own data folder. The temporary key file has mode
0600 and is removed after sign-in, failure, cancellation or an interrupted start. Provider commands
receive only its path.

On Docker each client has its own bridge with the web container. A second container using the existing
updater image listens only on loopback in that client's network namespace. Tailscale Serve terminates
HTTPS and passes HTTP to this relay, which verifies the device name against Lumen's CA over TLS to
the web container. NetBird passes the original TLS stream through. Caddy uses the existing address
list. The server can see a shared proxy address for several phones.

On Kubernetes the updater places each pair in a pod on its own node, alongside its volume.
Tailscale Serve reaches the web service on port 80 through the relay. NetBird needs the existing
HTTPS ingress, reachable from the pod under the installation domain with a valid certificate.
Point that domain at the peer in a [private zone](https://docs.netbird.io/manage/dns/custom-zones)
for the phones. Use port 8443 as in the link. The pod must keep resolving the original ingress.
The existing updater channel on TCP 8097 uses a token and carries the enrolment request in plain
text within the cluster. Keep this channel on a trusted network.

If you already manage a WireGuard network, you can instead use your existing tunnel and add the
reachable HTTPS address under **Server addresses**. Configure peers, DNS and certificates separately.
