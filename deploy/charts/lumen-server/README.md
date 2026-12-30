# Lumen Server on Kubernetes

## Install the release package

Download `lumen-server-chart.tgz` from the release. Use **Helm 3** and give Lumen its own namespace.
The chart starts the API, worker, web and Code in one pod, PostgreSQL and the device backup store
in separate pods, and an update service. The installer must be able to create a RoleBinding
to the built-in `edit` role. This lets the service change workloads and read Secrets throughout
the namespace. Installing the package over a source installation adds this access too, and that
first switch needs `--reset-values`: see [Upgrades](#upgrades-backup-and-removal).
If you cannot grant it, add `--set updater.enabled=false` to the command and manage updates
and backups separately.

```sh
helm upgrade --install lumen ./lumen-server-chart.tgz --namespace lumen --create-namespace \
  --wait --timeout 30m
helm test lumen --namespace lumen
kubectl --namespace lumen port-forward service/lumen-web 18080:80
```

Open http://localhost:18080 and follow the setup instructions printed by Helm. In
**Settings → Administration**, use **Server updates** for one-click updates. Under **Server backup**,
add an external SFTP, SMB or S3 destination, save the recovery sheet separately and enable the nightly schedule. Both the updater and the night pod need DNS and a route to the destination port. Use a DNS name or a fixed IP if local discovery is unavailable.
Recover a server backup **only on a fresh Docker host**. An in-cluster restore is unavailable.

Allow the usual three data volumes plus a 1 GiB claim for the service. Reserve quota for three
extra pods during updates (0.7 CPU and 3 GiB of memory limits in total). The database needs
twice its size plus 1 GiB free for an update. The temporary backup pod needs room on the
application node (one CPU and 2 GiB memory limits, 5 GiB temporary batches by default).
The app and the device backup store must run on the same node for this backup. The chart
prefers that placement but cannot guarantee it. Tight quotas can make `--wait` fail even
if the app is running.

The package supplies six image digests, the signed release, its public key and the channel.
Both sides derive the access word from the server key, including with `secrets.existingSecret`.
An optional `updater.existingSecret` takes precedence and must contain `token`.
See [Cluster with the update service](../../../docs/server-updates.md#cluster-with-the-update-service)
for operating details.

## Install from source

The source chart leaves the updater off. It can use the four local images built below or
[the private registry example](#installation-with-the-images-from-the-registry).
A local installation requires no registry, domain, prepared secrets or additional values file.

## Installation with the images from the registry

Build nothing. You need x86_64 with SSE4.2 (for “Code” also Landlock ABI6+),
a default StorageClass (20, 10 and 100 GiB are requested), about 15 GB for
the images on the node, `kubectl`, `helm`, an account on `git.example.com` with
read access to the packages of the organisation `lumen` and your own access token with only
`read:package`. The images and their digests are listed in
[`../examples/values-registry.yaml`](../examples/values-registry.yaml).

In the repository root with bash; the second line asks for the token without showing it:

```sh
kubectl create namespace lumen-test
read -rs -p 'Token (read:package): ' TOKEN; echo
kubectl --namespace lumen-test create secret docker-registry lumen-registry \
  --docker-server=git.example.com --docker-username=YOUR-USERNAME --docker-password="$TOKEN"
unset TOKEN
helm upgrade --install lumen deploy/charts/lumen-server --namespace lumen-test \
  -f deploy/charts/examples/values-registry.yaml --wait --timeout 30m
helm test lumen --namespace lumen-test
kubectl --namespace lumen-test port-forward service/lumen-web 18080:80
```

As long as the keys have not been created yet, the database may briefly show
`CreateContainerConfigError`. Read the setup key in a second
window:

```sh
kubectl --namespace lumen-test get secret lumen-secret \
  -o jsonpath='{.data.LUMEN_SETUP_TOKEN}' | base64 --decode; echo
```

Then open `http://localhost:18080` and under **Set up Lumen Server** enter the
**Setup key**, **Your name**, **Email** and a **Password** with
at least 14 characters, then **Create account**.

Updating: back up (see below), fetch the new state of the repository and run
the same `helm upgrade` command. Removing: `helm uninstall lumen
--namespace lumen-test`; PVCs and keys remain. For `ImagePullBackOff` check the user name,
token and read access to the packages; for `Pending` check the StorageClass and space.

## 1. Build the images and provide them on the nodes

A source build downloads the full 1.13 GB photo search model and its 34 MB
tokenizer. Only the compact search files (331 MB) go into the image. Published
builds take these files from the pinned model state.

In the repository root on Linux x86_64 with Docker/BuildKit:

```sh
docker build -f deploy/Dockerfile -t lumen-server-api:local .
docker build -f deploy/Dockerfile.web -t lumen-server-web:local .
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
docker build -t lumen-rest-server:local deploy/rest-server
```

Only with `updater.enabled`: `docker build -f deploy/Dockerfile.updater -t lumen-server-updater:local .`

These names match the chart defaults exactly. Kubernetes needs the images
in its own container runtime. A Docker build on your workstation does not put
them on other nodes automatically. With a local Kind cluster:

```sh
kind load docker-image lumen-server-api:local lumen-server-web:local lumen-code-runtime:local lumen-rest-server:local
# Only with updater.enabled
kind load docker-image lumen-server-updater:local
```

With `updater.enabled`, pin all images including `updater.image` by digest as described in
[Cluster with the update service](../../../docs/server-updates.md#cluster-with-the-update-service).
For a Kind cluster with another name, also pass `--name YOUR-CLUSTER`.
For other Kubernetes installations, provide the images on every suitable node
following their import procedure, or use your own registry as described
below. `imagePullPolicy: IfNotPresent` uses images that are present.

All four builds need only public package, model and source servers; a
private registry is not a build dependency. Base images, Python/Node packages,
models and OpenCode are fixed by digests, locks and hash checks.
OS packages come from the maintained Debian Bookworm repository; installed
versions are listed in `/usr/local/share/lumen/os-packages.txt`.

OpenCode's Linux isolation needs Landlock ABI6+
and seccomp. For Code builds/tests, an approved SSH target is configured in
Lumen. The chart does not mount the host's Docker socket.

## 2. Install with default values

```sh
helm upgrade --install lumen deploy/charts/lumen-server \
  --namespace lumen-test --create-namespace --wait --timeout 10m
helm test lumen --namespace lumen-test
kubectl --namespace lumen-test port-forward service/lumen-web 18080:80
```

Lumen is then reachable at **http://localhost:18080**. The default is a
local connection without Ingress. The cluster must have a default StorageClass with dynamic
ReadWriteOnce PVCs and fsGroup support.

The first setup needs the automatically generated setup key. Read it locally:

```sh
kubectl --namespace lumen-test get secret lumen-secret \
  -o jsonpath='{.data.LUMEN_SETUP_TOKEN}' | base64 --decode
```

Enter this key in the setup dialog. The notes after `helm install`
name the commands that match your release and namespace.

## Automatic keys and persistent data

On a new installation, only the init container
(`lumen-backend chart-init`) generates random
values for `LUMEN_SECRET_KEY`, `LUMEN_SETUP_TOKEN` and `LUMEN_DB_PASSWORD` and stores
them as the Kubernetes Secret `<Release>-secret`. On further starts or
upgrades it reads the same values. There are no shared default passwords and no
random keys in the Helm template; a repeated Argo CD rendering does not rotate them
either.

In the application pod, only the init container gets a short-lived Kubernetes API token. Its role
can read that one Secret and create Secrets in the installation namespace;
Kubernetes cannot restrict `create` to a resource name. The running
API, worker, web and Code containers do not get this API token. Code also
gets no database or master keys and no independent server mounts.

The update service and its temporary backup pod use a separate ServiceAccount with
the namespace access described above. Helm retains the Secret and the data claims,
including the updater claim, on uninstall. Existing keys are never overwritten.
If the Secret is missing while app data already exists, initialisation stops.
Restore the original Secret from the backup before restarting.

## Override only when needed

For your own domain with an existing Ingress controller, for example as
`lumen-values.local.yaml`:

```yaml
server:
  origin: https://lumen.example.org
  # Optional separate origin for private app previews:
  # previewOrigin: https://preview.example.org
ingress:
  enabled: true
  className: traefik
  tlsSecretName: lumen-tls
```

```sh
kubectl --namespace lumen create secret tls lumen-tls --cert=fullchain.pem --key=privkey.pem
helm upgrade --install lumen ./lumen-server-chart.tgz --namespace lumen \
  -f lumen-values.local.yaml --wait --timeout 10m
```

Leave the first line out where something in the cluster, such as cert-manager, provides that Secret.
With the source chart, use `deploy/charts/lumen-server` and your namespace instead.

DNS and TLS belong to the chosen domain. Secure cookies follow
HTTP/HTTPS from `server.origin` automatically; `server.cookieSecure` overrides this only when
needed. External access needs HTTPS, in particular for the Vault and other
browser functions that require a secure context. An enabled preview needs
a different HTTPS host name and a certificate for `*.preview.example.org`.

For each additional address in **Settings → Administration → Server addresses**, the operator
provides DNS, Ingress routing and a matching TLS certificate. Preserve the public Host header
and route to the same web service. The chart does not change Ingress resources when the list
changes. Keep the preview zone separate from every sign-in address.

Further optional changes:

- **Your own registry:** tag and push the images there and set `images.api`, `images.web`,
  `images.code` and `images.backups` to these addresses. `imagePullSecrets` takes
  registry credentials if needed. Use image digests for fixed releases. After
  another local build, load the new images into the nodes and restart the pods;
  the unchanged tag `local` does not trigger a Kubernetes rollout by itself.
- **Your own key management:** set `secrets.existingSecret` to an already
  existing Secret with the three keys named above. This removes
  the automatic generation and the initialisation role. On an
  upgrade from chart 0.1, keep the existing setting and the original Secret.
  Do not generate new keys or exchange credentials.
- **Storage:** `persistence.storageClass`, `appSize`, `databaseSize`, `backupSize`.
  The default sizes are 20, 10 and 100 GiB. These are infrastructure values.
- **Files in S3 storage** — Enter the service address in **Settings → Administration → Storage locations**,
  with or without the update service. To restrict outgoing connections, the cluster operator can use
  an egress NetworkPolicy if the cluster network supports it.
- **Tasks at the same time:** without `jobConcurrency` the number follows from the worker's memory
  (`resources.worker.limits.memory`, without a limit half of the node): 2.5 GiB besides the runs, 256 MiB
  per slot, at most 32. 6 GiB give 14 slots, 10 GiB 30. For 30 questions at once, set 10 GiB and
  4 CPU for the worker and 2 GiB for the database: the worker keeps one connection to it open per
  slot, and each one costs about 13 MiB there. `jobConcurrency` names a fixed number instead; the
  worker reports the number in force at start (`places=`).
- **Database connections:** the chart's database accepts 450. Lumen uses at most 435 at
  once (with all helper processes); it cannot use more. Your own database from `database-url`
  also needs `max_connections=450` and about 3 GiB.
- **Operation:** `resources`, `nodeSelector`, `tolerations`, `affinity` and additional
  approved API/worker storage through `extraEnv`, `extraVolumes`,
  `extraVolumeMounts`. Managed settings must not appear a second time in `extraEnv`.
  The database and backups are reachable only internally; the NetworkPolicies
  need a CNI that enforces them.

## Upgrades, backup and removal

For a chart change, run `helm upgrade` with the same release name, namespace and your
installation settings.

On the first switch from a source or registry installation to the package, add `--reset-values` and
give your own settings again (`helm get values lumen --namespace lumen` shows them), without
`images.*` and `updater.*`: the package brings its own registry and key. Of those, repeat only
`updater.existingSecret`, `updater.backupResources` and `updater.backupWorkBytes` if you had set
them, and `updater.enabled=false` if the updater should stay off. Whatever you leave out goes back
to its default, including `server.origin`, ingress, `secrets.existingSecret` and storage settings.
Without the flag Helm takes the previous values over, old images included, and the updater cannot
tell which version runs. The same command repairs such a switch.

Helm 3 keeps a running image when the updater Deployment already exists and the image comes from the
updater's registry. Otherwise the package digests apply. Explicit `images.*` and `updater.image`
values always win. If Lumen is busy, wait for the operation to end and retry.

Offline templates, a Helm rollback or a reinstall with an older chart can put old images on a
newer database. Use the update service for version changes. Do not use Helm 4 for this workflow.

The published images come without OpenCode: after an installation or an upgrade the API pod downloads it from its
makers on GitHub into `data/code-runtime/engine/` of the app PVC, and tasks wait until it is there. Without internet
access, copy `opencode-linux-x64-baseline.tar.gz` of the version named in the third-party notices unchanged into that
folder. The folder needs no backup.

```sh
kubectl --namespace lumen cp opencode-linux-x64-baseline.tar.gz \
  lumen-app-0:/data/code-runtime/engine/ --container api
```

Before updates, back up the database, the app PVC with its service keys, the backup PVC and the Kubernetes
Secret consistently and encrypted. A changed database password in the
Secret does not change the password of an existing PostgreSQL database.
`helm rollback` does not reset a database and does not replace a backup.

```sh
helm uninstall lumen --namespace lumen
```

The PVCs and keys remain. A new release with the same
name/namespace uses them again. Install the version that ran last, or a newer one: after updates
through the page, the package you first downloaded is older than the database. For up to two minutes
**Server updates** may say that it is not known which version runs here. If it stays that way, give the
service the `release.json` of the version you installed:

```sh
kubectl --namespace lumen exec -i deploy/lumen-updater -- lumen-updater offer < release.json
```

Delete the Secret and PVCs only after a deliberate
decision about the data. A permanent switch from automatic to externally
managed keys must preserve the same keys.

## Argo CD and checks

With Argo CD set `updater.enabled=false`. Its rendering cannot preserve changes made by the
update service. Argo CD uses the repository with `deploy/charts/lumen-server` as its Helm source.
A minimal example with the same default values is in
[`../examples/argocd-application.yaml`](../examples/argocd-application.yaml).
The self-built images must be available on the nodes there too.
The example synchronises manually and is not applied by this chart.

```sh
scripts/test-server.sh chart
helm lint --strict deploy/charts/lumen-server
```

The `chart` stage belongs to the check pipeline and needs `helm` in `PATH` or
`LUMEN_HELM_BIN`; a cluster is not needed. The test values under
`tests` are synthetic render fixtures.

On 2026-12-30 a package made from an earlier state of this source was tried on one node in a virtual
machine (k3s 1.36.8 with its local storage, Helm 3.19): installation and `helm test`, the first account, a note, a file, a
command on Lumen's computer with a stand-in for the AI model, an own address through Traefik with a
self-signed certificate, the nightly server backup to S3 and its restore on a fresh Docker host, an
update from the page, an update that fails and goes back by itself, a hard restart, and the removal.
Its images were put together from an earlier build and the new programs. In that run every server backup
failed once the computer had restarted. The chart's part of the fix, `fsGroupChangePolicy`, was tried
there afterwards; that the update service corrects rights that are already wrong is covered by a test
only. Not tried: several nodes, other storage drivers, a public certificate, the preview address, the
diagnostics page, enforced NetworkPolicies, and the download of OpenCode from inside the cluster. An
earlier chart also ran under Pod Security `restricted`.

Background:
[Helm Charts](https://helm.sh/docs/topics/charts/),
[Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/),
[Argo CD Helm rendering](https://argo-cd.readthedocs.io/en/stable/user-guide/helm/).
