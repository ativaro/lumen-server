# Lumen Server for external testers

> The path “with the ready-made images from the registry” requires access to a private registry (account and access token, see below); it is not open to everyone. The public images under `ghcr.io/ativaro` belong to the [one-command path for a single server](../../../README.md#install-with-one-command); the example values of this chart do not name them. For everyone else, “build it yourself” applies (sections 1 and 2 below).

By default server updates stay with Helm or with the existing GitOps manager, and the chart grants the update
service no cluster rights. With `updater.enabled` the chart adds the update service with one click install and
automatic way back; it gets the built-in role `edit` in its own namespace. So far it has only been tested with
stand-ins, not on a real cluster: try it on a test cluster first. Setup, rights and limits:
[Cluster with the update service](../../../docs/server-updates.md#cluster-with-the-update-service). The private
Forgejo registry can be used through the existing `imagePullSecrets`.

The chart starts with its default values if the four self-built
Lumen images are available on the Kubernetes nodes. This first local
installation needs no registry of your own, no domain, no prepared secrets and no
additional values files.

There are two paths: [with the ready-made images from the registry](#installation-with-the-images-from-the-registry)
or build it yourself (sections 1 and 2).

The published state contains API, worker, web and Code in one shared
pod, plus PostgreSQL and the backup receiver in separate pods. This does not
anticipate the ongoing rewrite in Rust. Existing installations and data
are not taken over automatically.

## Installation with the images from the registry

Build nothing. You need x86_64 with AVX2 (for “Code” also Landlock ABI6+),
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

Local search by meaning needs AVX2, and OpenCode's Linux isolation needs Landlock ABI6+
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

The first setup needs the automatically generated setup token. Read it locally:

```sh
kubectl --namespace lumen-test get secret lumen-secret \
  -o jsonpath='{.data.LUMEN_SETUP_TOKEN}' | base64 --decode
```

Enter this token in the setup dialog. The notes after `helm install`
name the commands that match your release and namespace.

## Automatic keys and persistent data

On a new installation, only the init container
(`lumen-backend chart-init`) generates random
values for `LUMEN_SECRET_KEY`, `LUMEN_SETUP_TOKEN` and `LUMEN_DB_PASSWORD` and stores
them as the Kubernetes Secret `<Release>-secret`. On further starts or
upgrades it reads the same values. There are no shared default passwords and no
random keys in the Helm template; a repeated Argo CD rendering does not rotate them
either.

Only the init container gets a short-lived Kubernetes API token. Its role
can read that one Secret and create Secrets in the installation namespace;
Kubernetes cannot restrict `create` to a resource name. The running
API, worker, web and Code containers do not get this API token. Code also
gets no database or master keys and no independent server mounts.

The Secret and the three PVCs are kept on `helm uninstall`. Existing
keys are never overwritten. If the Secret is missing while app data already
exists, initialisation aborts: restore the original Secret from the backup
instead of putting new keys over existing data.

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
helm upgrade --install lumen deploy/charts/lumen-server --namespace lumen-test \
  -f lumen-values.local.yaml --wait --timeout 10m
```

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

The published images come without OpenCode: after an installation or an upgrade the API pod downloads it from its
makers on GitHub into `data/code-runtime/engine/` of the app PVC, and tasks wait until it is there. Without internet
access, copy `opencode-linux-x64-baseline.tar.gz` of the version named in the third-party notices unchanged into that
folder (`kubectl cp`). The folder needs no backup.

Before updates, back up the database, the app PVC with its service keys, the backup PVC and the Kubernetes
Secret consistently and encrypted. A changed database password in the
Secret does not change the password of an existing PostgreSQL database.
`helm rollback` does not reset a database and does not replace a backup.

```sh
helm uninstall lumen --namespace lumen-test
```

The PVCs and keys remain. A new release with the same
name/namespace uses them again. Delete the Secret and PVCs only after a deliberate
decision about the data. A permanent switch from automatic to externally
managed keys must preserve the same keys.

## Argo CD and checks

Argo CD uses the repository with `deploy/charts/lumen-server` as its Helm source.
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
`tests` are synthetic render fixtures. Chart 0.2.0 was checked with Helm 4.3.1 and
Kubernetes 1.35.8 under Pod Security `restricted`: installation without a
values file, automatic keys, account/note, upgrade and reinstallation
with preserved data, and abort when the original keys are lost. The
build check also covers the web start script with Windows line endings.
An external TLS Ingress and CNI-specific NetworkPolicy enforcement were
not part of this local installation test. Chart 0.2.3 was simulated on 2026-12-07 with
the registry images without a cluster, in Docker (init steps, all
containers, web paths, setup page); a cluster installation and
pulling the images over `git.example.com` are still outstanding. Background:
[Helm Charts](https://helm.sh/docs/topics/charts/),
[Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/),
[Argo CD Helm rendering](https://argo-cd.readthedocs.io/en/stable/user-guide/helm/).
