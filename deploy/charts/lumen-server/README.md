# Lumen Server für externe Tester

> Der Weg „mit den fertigen Abbildern aus der Registry“ setzt Zugang zu einer privaten Registry voraus (Konto und Zugriffstoken, siehe unten); sie steht nicht allgemein offen. Die öffentlichen Abbilder unter `ghcr.io/ativaro` gehören zum [Ein-Befehl-Weg für einen einzelnen Server](../../../README.md#install-with-one-command); die Beispielwerte dieses Charts nennen sie nicht. Für alle anderen gilt „selbst bauen“ (Abschnitte 1 und 2 unten).

Server-Updates bleiben bei Helm beziehungsweise dem vorhandenen GitOps-Verwalter.
Die Lumen-Verwaltung zeigt diesen Betriebsmodus an; das Chart installiert keinen
Docker-Updater und vergibt keine zusätzlichen Clusterrechte. Die private
Forgejo-Registry kann über die bestehenden `imagePullSecrets` verwendet werden.

Das Chart startet mit seinen Standardwerten, wenn die vier selbst gebauten
Lumen-Images auf den Kubernetes-Nodes verfügbar sind. Für diese erste lokale
Installation sind keine eigene Registry, Domain, vorbereiteten Secrets oder
zusätzlichen Values-Dateien nötig.

Es gibt zwei Wege: [mit den fertigen Abbildern aus der Registry](#installation-mit-den-abbildern-aus-der-registry)
oder selbst bauen (Abschnitte 1 und 2).

Der veröffentlichte Stand enthält API, Worker, Web und Code in einem gemeinsamen
Pod, dazu PostgreSQL und den Backup-Empfänger in getrennten Pods. Der laufende
Rust-Umbau wird hiermit nicht vorweggenommen. Vorhandene Installationen und Daten
werden nicht automatisch übernommen.

## Installation mit den Abbildern aus der Registry

Nichts bauen. Du brauchst x86_64 mit AVX2 (für „Code“ zusätzlich Landlock ABI6+),
eine Standard-StorageClass (angefordert werden 20, 10 und 100 GiB), rund 15 GB für
die Abbilder auf dem Node, `kubectl`, `helm`, ein Konto auf `git.example.com` mit
Leserecht auf die Pakete der Organisation `lumen` und ein eigenes Zugriffstoken nur
mit `read:package`. Die Abbilder samt Digests stehen in
[`../examples/values-registry.yaml`](../examples/values-registry.yaml).

Im Repository-Stamm mit bash; die zweite Zeile fragt das Token verdeckt ab:

```sh
kubectl create namespace lumen-test
read -rs -p 'Token (read:package): ' TOKEN; echo
kubectl --namespace lumen-test create secret docker-registry lumen-registry \
  --docker-server=git.example.com --docker-username=DEIN-BENUTZERNAME --docker-password="$TOKEN"
unset TOKEN
helm upgrade --install lumen deploy/charts/lumen-server --namespace lumen-test \
  -f deploy/charts/examples/values-registry.yaml --wait --timeout 30m
helm test lumen --namespace lumen-test
kubectl --namespace lumen-test port-forward service/lumen-web 18080:80
```

Solange die Schlüssel noch nicht angelegt sind, darf die Datenbank kurz
`CreateContainerConfigError` zeigen. Den Einrichtungsschlüssel in einem zweiten
Fenster auslesen:

```sh
kubectl --namespace lumen-test get secret lumen-secret \
  -o jsonpath='{.data.LUMEN_SETUP_TOKEN}' | base64 --decode; echo
```

Dann `http://localhost:18080` öffnen und unter **Lumen Server einrichten** den
**Einrichtungsschlüssel**, **Dein Name**, **E-Mail** und ein **Passwort** mit
mindestens 14 Zeichen eintragen, dann **Konto erstellen**.

Aktualisieren: sichern (siehe unten), den neuen Stand des Repositorys holen und
denselben `helm upgrade`-Befehl ausführen. Entfernen: `helm uninstall lumen
--namespace lumen-test`; PVCs und Schlüssel bleiben. Bei `ImagePullBackOff` Benutzername,
Token und Leserecht auf die Pakete prüfen, bei `Pending` StorageClass und Platz.

## 1. Images bauen und auf den Nodes bereitstellen

Im Repository-Stamm auf Linux x86_64 mit Docker/BuildKit:

```sh
docker build -f deploy/Dockerfile -t lumen-server-api:local .
docker build -f deploy/Dockerfile.web -t lumen-server-web:local .
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
docker build -t lumen-rest-server:local deploy/rest-server
```

Diese Namen entsprechen genau den Chart-Defaults. Kubernetes benötigt die Images
in seiner eigenen Container-Laufzeit. Ein Docker-Build auf dem Arbeitsplatz legt
sie nicht automatisch auf anderen Nodes ab. Bei einem lokalen Kind-Cluster:

```sh
kind load docker-image lumen-server-api:local lumen-server-web:local lumen-code-runtime:local lumen-rest-server:local
```

Bei einem anders benannten Kind-Cluster zusätzlich `--name DEIN-CLUSTER` angeben.
Bei anderen Kubernetes-Installationen die Images nach deren Importverfahren auf
jedem passenden Node bereitstellen oder die unten beschriebene eigene Registry
verwenden. `imagePullPolicy: IfNotPresent` nutzt vorhandene Images.

Alle vier Builds benötigen nur öffentliche Paket-, Modell- und Quellserver; eine
private Registry ist keine Build-Abhängigkeit. Basis-Images, Python-/Node-Pakete,
Modelle und OpenCode sind über Digests, Locks und Hashprüfungen festgelegt.
OS-Pakete kommen aus dem gepflegten Debian-Bookworm-Repository; installierte
Versionen stehen in `/usr/local/share/lumen/os-packages.txt`.

Die lokale Bedeutungssuche benötigt AVX2, OpenCodes Linux-Isolation Landlock ABI6+
und seccomp. Für Code-Builds/Tests wird in Lumen ein freigegebenes SSH-Ziel
konfiguriert. Das Chart bindet keinen Host-Docker-Socket ein.

## 2. Mit Standardwerten installieren

```sh
helm upgrade --install lumen deploy/charts/lumen-server \
  --namespace lumen-test --create-namespace --wait --timeout 10m
helm test lumen --namespace lumen-test
kubectl --namespace lumen-test port-forward service/lumen-web 18080:80
```

Lumen ist danach unter **http://localhost:18080** erreichbar. Der Standard ist eine
lokale Verbindung ohne Ingress. Ein Standard-StorageClass mit dynamischen
ReadWriteOnce-PVCs und fsGroup-Unterstützung muss im Cluster vorhanden sein.

Die Ersteinrichtung benötigt das automatisch erzeugte Setup-Token. Lokal auslesen:

```sh
kubectl --namespace lumen-test get secret lumen-secret \
  -o jsonpath='{.data.LUMEN_SETUP_TOKEN}' | base64 --decode
```

Dieses Token im Einrichtungsdialog eingeben. Die Anleitung nach `helm install`
nennt die zu deinem Release und Namespace passenden Befehle.

## Automatische Schlüssel und dauerhafte Daten

Bei einer neuen Installation erzeugt ausschließlich der Init-Container
(`lumen-backend chart-init`) zufällige
Werte für `LUMEN_SECRET_KEY`, `LUMEN_SETUP_TOKEN` und `LUMEN_DB_PASSWORD` und speichert
sie als Kubernetes-Secret `<Release>-secret`. Er liest bei weiteren Starts oder
Upgrades dieselben Werte. Es gibt keine gemeinsamen Standardpasswörter und keine
Zufallsschlüssel im Helm-Template; auch ein erneutes Argo-CD-Rendering rotiert sie
nicht.

Nur der Init-Container bekommt ein kurzlebiges Kubernetes-API-Token. Seine Rolle
kann das eine Secret lesen und Secrets im Installations-Namespace anlegen;
Kubernetes kann `create` nicht auf einen Ressourcennamen begrenzen. Die laufenden
API-, Worker-, Web- und Code-Container erhalten dieses API-Token nicht. Code erhält
auch keine Datenbank-/Master-Schlüssel oder unabhängigen Server-Mounts.

Das Secret und die drei PVCs bleiben bei `helm uninstall` erhalten. Vorhandene
Schlüssel werden nie überschrieben. Fehlt das Secret bei bereits vorhandenen
App-Daten, bricht die Initialisierung ab: Original-Secret aus der Sicherung
wiederherstellen, statt neue Schlüssel über bestehende Daten zu legen.

## Nur bei Bedarf überschreiben

Für eine eigene Domain mit einem vorhandenen Ingress-Controller zum Beispiel als
`lumen-values.local.yaml`:

```yaml
server:
  origin: https://lumen.example.org
  # Optionaler eigener Ursprung für private App-Vorschauen:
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

DNS und TLS gehören zur gewählten Domain. Sichere Cookies folgen automatisch
HTTP/HTTPS aus `server.origin`; `server.cookieSecure` überschreibt das nur bei
Bedarf. Externe Zugriffe benötigen HTTPS, insbesondere für Vault und andere
Browserfunktionen mit Secure-Context-Anforderung. Eine aktivierte Vorschau braucht
einen anderen HTTPS-Hostnamen und ein Zertifikat für `*.preview.example.org`.

Weitere optionale Änderungen:

- **Eigene Registry:** Images dorthin taggen/pushen und `images.api`, `images.web`,
  `images.code` sowie `images.backups` auf diese Adressen setzen. `imagePullSecrets` nimmt bei Bedarf
  Registry-Zugänge auf. Für feste Releases Image-Digests verwenden. Beim erneuten
  lokalen Build die neuen Images in die Nodes laden und die Pods neu starten;
  der unveränderte Tag `local` löst selbst kein Kubernetes-Rollout aus.
- **Eigene Schlüsselverwaltung:** `secrets.existingSecret` auf ein bereits
  vorhandenes Secret mit den drei oben genannten Schlüsseln setzen. Dadurch
  entfallen automatische Erzeugung und die Initialisierungsrolle. Bei einem
  Upgrade aus Chart 0.1 die vorhandene Einstellung und das Original-Secret
  beibehalten. Keine Schlüssel neu erzeugen oder Zugangsdaten austauschen.
- **Speicher:** `persistence.storageClass`, `appSize`, `databaseSize`, `backupSize`.
  Standardgrößen sind 20, 10 und 100 GiB. Das sind Infrastrukturwerte.
- **Aufträge gleichzeitig:** `jobConcurrency` (Standard 3, höchstens 16). Jeder Platz
  braucht rund 0,5 GiB Speicher im Worker (8 Plätze etwa 4,5 GiB, gerechnet) und hält
  zwei der 100 Datenbankverbindungen. Bei einem Speicherlimit in `resources.worker`
  dieses mit anheben.
- **Betrieb:** `resources`, `nodeSelector`, `tolerations`, `affinity` und zusätzliche
  freigegebene API-/Worker-Speicher über `extraEnv`, `extraVolumes`,
  `extraVolumeMounts`. Verwaltete Einstellungen dürfen nicht doppelt in `extraEnv`
  stehen. Datenbank und Backups sind nur intern erreichbar; die NetworkPolicies
  benötigen ein CNI mit entsprechender Durchsetzung.

## Upgrades, Sicherung und Entfernen

Vor Updates Datenbank, App-PVC samt Dienstschlüsseln, Backup-PVC und das Kubernetes-
Secret konsistent und verschlüsselt sichern. Ein geändertes Datenbankpasswort im
Secret ändert das Passwort einer vorhandenen PostgreSQL-Datenbank nicht.
`helm rollback` setzt keine Datenbank zurück und ersetzt kein Backup.

```sh
helm uninstall lumen --namespace lumen-test
```

Die PVCs und Schlüssel bleiben bestehen. Ein erneuter Release mit demselben
Namen/Namespace verwendet sie wieder. Secret und PVCs nur nach einer bewussten
Datenentscheidung löschen. Ein dauerhafter Wechsel von automatischen zu extern
verwalteten Schlüsseln muss dieselben Schlüssel bewahren.

## Argo CD und Prüfung

Argo CD verwendet das Repository mit `deploy/charts/lumen-server` als Helm-Quelle.
Ein minimales Beispiel mit denselben Standardwerten liegt unter
[`../examples/argocd-application.yaml`](../examples/argocd-application.yaml).
Die selbst gebauten Images müssen auch dort auf den Nodes verfügbar sein.
Das Beispiel synchronisiert manuell und wird durch dieses Chart nicht angewendet.

```sh
scripts/test-server.sh chart
helm lint --strict deploy/charts/lumen-server
```

Die Stufe `chart` gehört zur Prüfstrecke und braucht `helm` im `PATH` oder
`LUMEN_HELM_BIN`; ein Cluster ist nicht nötig. Die Prüfwerte unter
`tests` sind synthetische Render-Fixtures. Chart 0.2.0 wurde mit Helm 4.3.1 und
Kubernetes 1.35.8 unter Pod Security `restricted` geprüft: Installation ohne
Values-Datei, automatische Schlüssel, Konto/Notiz, Upgrade und Neuinstallation
mit erhaltenen Daten sowie Abbruch bei verlorenen Originalschlüsseln. Die
Build-Prüfung umfasst auch das Web-Startskript mit Windows-Zeilenenden.
Ein externer TLS-Ingress und CNI-spezifische NetworkPolicy-Durchsetzung waren
nicht Teil dieses lokalen Installationstests. Chart 0.2.3 wurde am 07.12.2026 mit
den Registry-Abbildern ohne Cluster in Docker nachgestellt (Init-Schritte, alle
Container, Web-Wege, Einrichtungsseite); eine Cluster-Installation und der
Abbildabruf über `git.example.com` stehen noch aus. Grundlagen:
[Helm Charts](https://helm.sh/docs/topics/charts/),
[Kubernetes-RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/),
[Argo-CD-Helm-Rendering](https://argo-cd.readthedocs.io/en/stable/user-guide/helm/).
