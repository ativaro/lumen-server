# Installing and operating Lumen Server

The shared installer supports self-built images as well as fixed
release packages. Docker is the default for a single Linux x86_64 host;
Kubernetes uses the same program with the existing Helm chart.
The application and its data contracts stay identical. The messages of `./lumen` and `./lumen updates` appear
in German if `LC_ALL`, `LC_MESSAGES` or `LANG` (the first one that is not empty) starts with `de`, otherwise in English.
The hints name the command in a form that works where it appears: in the source tree as `./lumen …`, in the installed package
(default `/srv/lumen`, readable only by the administrator) as `sudo /srv/lumen/lumen …`.

Before installing, [check the host and choose a stable address](https://github.com/ativaro/lumen-server/blob/main/docs/README.md#install-with-one-command).
That guide covers older kernels on Ubuntu and Debian, Windows, macOS, WSL2 and the memory warning.
On Debian 12 install `docker-compose-plugin` from the official Docker repository for Debian.
Check that `docker compose version` works. The old `docker-compose` is not enough.

## Server backup

On Docker, use **Settings → Administration → Server backup** to set up off-site copies.
To [restore a server](../../docs/server-recovery.md), open the setup link on an empty installation before creating an account. Server backups omit `.env`, so on the replacement server reapply `LUMEN_STORAGE_ROOTS` for NAS folders and `LUMEN_STORAGE_S3_ORIGINS` for buckets that remain in use. On Kubernetes without the update service, keep using your current backup method. The release package includes that service and Server backup, see the [Helm chart guide](../charts/lumen-server/README.md).

## Updates through Lumen

Under **Settings → Administration → Server updates**, the service prepares updates
automatically on a new installation. With **Install now** or **Later** you
decide when the installation with a backup may start. If the server stays busy for the whole
hour, you choose again. The update also covers the
update service itself and the programs `lumen` and `updates` on the server. The
installation command from the README switches on the update service; whoever unpacks the package
themselves or installs from the source tree runs `./lumen updates start` once for this
(add `--directory` for a data folder of your own). The service is set up with the
channel, the registry and the verification key of the package, without a question and without
signing in. It survives restarts of the application. Automatic installation is switched
off at first. `./lumen updates configure` sets up a channel of your own or a private one.
[Setup and way back](../../docs/server-updates.md);
[what an update brings](../../docs/server-updates.md#what-an-update-brings).

On Kubernetes, the existing release management can provide verified versions
and pick up the request. The setup is done by the operator.
The web app needs no cluster permissions for this.

## OpenCode

The published images do not contain OpenCode, the program that carries out Lumen's model runs: Lumen downloads it
itself from its makers on GitHub (about 130 MB), and their terms apply to it. During an update this happens before
the switch; an update from 2026.12.7 or older downloads it after the start. After a new installation or a restore, tasks wait until it is there and then start by themselves; Lumen
says how far it is. An image you build yourself contains the program.

Without internet access, copy `opencode-linux-x64-baseline.tar.gz` of the version named in
[the third-party notices](../../THIRD_PARTY_NOTICES.md) unchanged into the engine folder as administrator, after the
one-command installation:

```sh
sudo install -m 0644 opencode-linux-x64-baseline.tar.gz /srv/lumen/instance/app/code-runtime/engine/
```

Lumen creates the folder at its first start and picks the file up within five minutes. With another data folder, it
is `app/code-runtime/engine/` in that one.

## Simple installation from the repository

Requirements: Linux x86_64 with at least two processor cores, SSE4.2 and
kernel 6.12 or newer (Landlock ABI 6), Docker Engine, Docker Compose and, for building yourself,
Docker Buildx (Ubuntu: `docker-buildx`), access to the local Docker service and
internet for public build dependencies. Before
loading or building, the installer checks the number of cores, SSE4.2 and the Linux kernel. Python and Node
do not need to be installed on the host.

```sh
./lumen install --build
```

The procedure shows its steps, builds API, web and Code, creates private keys
once and waits for the services. Then it checks the actual
web page and opens the private setup link. Without a graphical session or
with `--no-open`, only the link is shown. It contains the setup code in the
URL fragment; do not share it or copy it into tickets. After the first sign-in,
the administrator setup is locked.

Default address: **http://localhost:18080**. Default data:
`${XDG_DATA_HOME:-$HOME/.local/share}/lumen-server/instance`.
HTTP is allowed only with a local bind address. The installer
does not open any unencrypted access to other devices for it.

```sh
./lumen install --build --directory /srv/lumen --no-open
```

A new data folder must be empty. Foreign contents, symlinks and altered
private configuration are rejected. An existing installation keeps using
its keys and data. The versioned image references are in `images.env`
in the private data folder; later changes of a Docker tag do not silently switch a
running installation to another image. Next to it is the
`compose.yaml` of the installed version; `install` writes it together with the
images, do not change it by hand. Your own settings belong in `.env` and `compose.override.yaml`.

The API build contains existing media and AI runtimes and takes several
GiB. The installer shows the available Docker storage; the actual space
and time needed depend on the build cache, models and the Docker file system. It
does not clean up other people's images, containers, caches or volumes.

## Operation and new source states

```sh
./lumen status
./lumen logs
./lumen stop
./lumen start
./lumen link
./lumen password-link
```

`password-link` prints a link with which a person who forgot the password sets a new one
(`password-link name@example.org`; without an address for the only administrator). See
[Keeping access to your account](../../docs/account-access.md), also for Kubernetes.

With a different data folder, add `--directory /srv/lumen` every time.
Start and stop delete no data and build no images. If a service was stopped or
restarted by hand and `worker` or `code-runtime` have lost the network of `api`
because of it, `./lumen start` restarts all services, including the
database. `install --build`,
in contrast, builds the current source state and starts the chosen installation with it.
The previous image references stay in `images.previous.env`; that is not a
database backup and not an automatic data rollback. Before updates, back up the private
keys, app data and a consistent database state in encrypted form.

The earlier call `./install-source.sh` leads
to the same procedure. For automated calls, `--no-open` and explicit
values are available. On errors, the installer does not report a successful start;
data that was created is kept for diagnosis and resumption.

## Making it reachable from other devices

```sh
./lumen install --build --directory /srv/lumen \
  --origin https://lumen.example.org --bind 0.0.0.0 --email admin@example.org
```

DNS must point to this host; the HTTPS port must be reachable. An
existing installation keeps its original address. To add another address, use
**Settings → Administration → Server addresses**. Point the name at the server
and use the same published HTTPS port. Open the new address and sign in there
before making it the main address for links and service sign-in. Update the
redirect addresses at the services and sign in again. Devices keep their pairing
but may need a different address to reach the server.

The bundled HTTPS gateway issues local certificates for additional names, even
with a public certificate on the original site. With Kubernetes or your own
gateway, configure certificates there.

Clients connecting by IP without SNI can receive only one default certificate.
If your router assigns a new IP address, open Lumen at that address. Under
**Settings → Administration → Server addresses**, select **Use as main address**.
This replaces any IP address you added earlier. The installation address stays
in the list. To switch back, open the old address and make it the main address.

Restart the bundled web service after switching. The browser may warn until then.
The certificate follows the main address if it is an IP address. Otherwise it
covers the installation IP or, for an installation with a name, the one IP you
can add. Use names for other addresses. If the API is unavailable when the web
service starts on an installation IP, the original site starts alone. Restart
the web service once the API is available to pick up your changes again.

Without a domain of your own, the server's IP address is enough; Lumen issues the certificate
itself, without `--email`. The IP address must stay the same. For the example below, the installer
shows this reminder before setup and again at the end.

> The IP address 192.168.1.20 must stay the same, or you will not find Lumen after a restart. At home, reserve it in your router.

```sh
./lumen install --build --directory /srv/lumen --origin https://192.168.1.20
```

Without `--email`, direct Docker operation uses a local certificate authority,
and the browser warns until a device trusts it. This needs no terminal on
the server: setup and sign-in lead to **Set up this device**
(`/geraet-einrichten`). There the device downloads the public certificate and finds the
steps for Windows, macOS, Linux, Android and iPhone/iPad. Lumen Desktop needs none of
this: its connection link carries the certificate (Lumen Desktop 1.2.0-280 or newer).
The web server hands out only
this one file under `/lumen-server-ca.crt`. At the end of the installation, its
SHA-256 fingerprint is shown for comparison. Whoever needs the file on the server itself,
for example for `--ca-file` of the connector, gets it with `./lumen certificate`.
With `--email`, use the additional site for its local root. The original site
keeps its public certificate.

Certificate checking is not switched off. For localhost, the plain
HTTP default path is intended. The database and the Code controller are not
published as public ports. OpenCode gets its own working copy and
its private profile; builds/tests use the SSH target set up in Lumen.
No Docker socket is mounted into the application or the Code runtime.

## Using an existing Kubernetes

In addition, `kubectl` and Helm are needed. The installer does not create a
cluster itself and does not change the saved current context.

For an existing local Kind cluster:

```sh
./lumen install --build --kubernetes --context kind-my-cluster
```

The images are built and loaded into the selected cluster automatically.
The Helm release is called `lumen-server` by default, the namespace `lumen-test`.
Both can be chosen with `--name` and `--namespace`. After installation and the Helm test,
the installer establishes the local connection to `http://localhost:18080` and
opens the setup. This call keeps the connection open in the terminal.
Ctrl+C ends only the local access; the installation keeps running in the cluster.

Other clusters need a registry that the operator can reach:

```sh
./lumen install --build --kubernetes --context my-cluster \
  --registry registry.example.org/my-team --values lumen-values.local.yaml
```

Sign in with `docker login` beforehand if necessary. Only the
self-built images are provided there; GHCR or an internal Lumen registry
are not required. The tags contain the image hash, so that a new
build automatically triggers the matching Kubernetes rollout. The values file is
optional and is passed to the existing Helm chart, for example for Ingress, TLS,
StorageClass or resources. With HTTPS, `--origin` enables the Ingress.
Registry sign-in for the cluster nodes remains the operator's job
(`imagePullSecrets` in the chart). DNS/TLS reachability of an external domain
is not set up automatically by this.

```sh
./lumen status --kubernetes --context my-cluster
./lumen logs --kubernetes --context my-cluster
```

Details on PVCs, automatic Secrets, upgrades and removal:
[Helm chart](../charts/lumen-server/README.md). An existing data store is not
taken over automatically here either.

## Meetings

The bundled service `lumen-meet` (LiveKit) handles sound, picture and shared screen. There is nothing to set:
the update service starts it after the installation and after an update, at the latest after about a minute, and
downloads its image once for it. If that fails, Lumen keeps running without meetings and tries again every
15 minutes; `docker logs lumen-server-updater` shows the last reason. Without the update service (`./lumen install`
alone, source tree) there is no bundled service.

For sound and picture, the devices connect directly to two ports of the server: **7881 (TCP)** and
**7882 (UDP)**. If one is taken, Lumen takes the next free pair (7891 and 7892 and so on); which ones they are
is written in `updater-api/meetings.json` in the data folder. It is enough if only the TCP port gets through; with UDP
the connection is better.

* **In the same network:** the firewall of the server or of the provider must let both through. Ubuntu's `ufw` does
  not hold back ports that Docker publishes; a firewall in front of it (router, cloud provider) does.
* **From outside:** on the router, forward both ports under the same numbers to the server, in addition to the
  HTTPS port.

The devices are told the address at which Lumen is reached (the number from the web address, or what
its name stands for). If what the name stands for changes (home connection), the service follows by itself. Limits: it does
not resolve names that are known only in your own network (`.local`, entries in `/etc/hosts`); if a name points
outwards and the router does not let devices in your own network back in over that address, meetings do not work there.
If Lumen is published only on the machine itself (`LUMEN_BIND` is `127.0.0.1`, for example behind a proxy of your own) but
the web address is a different one, there is no bundled service: no device would reach its two ports.
Whoever enters their own LiveKit server with all four `LUMEN_LIVEKIT_*` in `.env` keeps it; the bundled one
does not start then.

## Ready-made installation package

Without building yourself, the command from the repository's README installs a verified package with fixed image digests, the
start script, the licences, the verification key and the address of the update channel. It puts it under `/srv/lumen`, installs
Docker Engine and Docker Compose from Ubuntu 26.04 or Debian 13 if needed and runs the following steps. With an already unpacked package, the same works by hand:

```sh
./lumen check                                   # check processor, SSE4.2 and kernel, warn about no AVX2, low memory, WSL2
./lumen install --origin https://192.168.1.20   # instead of the IP address, a domain of your own with --email is possible
./lumen updates start
```

The images are listed with fixed digests in `images.env`; Docker downloads them anonymously from the registry named in `update-source.json`.
The database there is an unchanged copy of the official PostgreSQL image. Without `--directory`, the data is in the
folder `instance` next to the start script. `--build` exists only in the source repository. The check rules are the same as
for building yourself.
