# Lumen Server für externe Tester

Dieses Chart paketiert den veröffentlichten Python-Server: API, Worker, Web und
Code-Dienst teilen einen Pod; PostgreSQL und der Backup-Empfänger laufen getrennt.
Es erzeugt keine Projekt-Pods, bindet keinen Docker-Socket ein und benötigt keine
Cluster-Verwaltungsrechte in den Containern. Neue Installationen werden hiermit
erstellt; bestehende Lumen-Daten werden nicht automatisch übernommen.

## Vertrag und Prüfung

- Alle drei Lumen-Images lassen sich aus dem Repository ohne interne Registry bauen.
- Betreiber wählen erreichbare Image-Adressen oder laden die Images in ihre Nodes.
- Ein vorhandenes Kubernetes-Secret liefert die stabilen Server-, Setup- und
  Datenbankzugänge. Helm erzeugt oder rotiert keine Schlüssel.
- App-Daten, Dienstschlüssel, Datenbank und Backups bleiben bei einem Uninstall
  erhalten. Ein Image-Rollback setzt keine Datenbank zurück.
- Geprüft werden Image-Builds, Helm-Lint/Rendering, Secret-/Mount-Grenzen,
  Kubernetes-Manifeste und ein eigener Installations-Smoke-Test.

## Images selbst bauen

Im Repository-Stamm auf einem Linux-x86_64-Rechner mit Docker/BuildKit:

```sh
export LUMEN_TEST_REGISTRY=registry.example.org/mein-team
export LUMEN_TEST_TAG=$(git rev-parse --short=12 HEAD)
docker build -f deploy/Dockerfile -t "$LUMEN_TEST_REGISTRY/lumen-api:$LUMEN_TEST_TAG" .
docker build -f deploy/Dockerfile.web -t "$LUMEN_TEST_REGISTRY/lumen-web:$LUMEN_TEST_TAG" .
docker build -f deploy/Dockerfile.code-runtime -t "$LUMEN_TEST_REGISTRY/lumen-code:$LUMEN_TEST_TAG" .
docker push "$LUMEN_TEST_REGISTRY/lumen-api:$LUMEN_TEST_TAG"
docker push "$LUMEN_TEST_REGISTRY/lumen-web:$LUMEN_TEST_TAG"
docker push "$LUMEN_TEST_REGISTRY/lumen-code:$LUMEN_TEST_TAG"
```

Ersetze die Beispiel-Registry durch deine erreichbare Registry und melde dich bei
Bedarf zuvor interaktiv mit `docker login` an. Es gibt keine Abhängigkeit von
`git.example.com`. Die Images benötigen öffentliche Paket-, Modell- und Quellserver
während des Builds. Basis-Images, Python-/Node-Pakete, Modelle und OpenCode sind
über die bestehenden Digests, Locks und Hashprüfungen festgelegt. OS-Pakete kommen
aus dem gepflegten Debian-Bookworm-Repository; ihre installierten Versionen stehen
unter `/usr/local/share/lumen/os-packages.txt`. Für einen eingefrorenen Stand die
gebauten Images anschließend per Registry-Digest verwenden.

Die lokale Bedeutungssuche benötigt AVX2; OpenCodes bestehende Linux-Isolation
benötigt Landlock ABI6+ und seccomp. Der Build allein beweist diese Laufzeitfähigkeit
nicht. Für Code-Builds/Tests wird ein freigegebenes SSH-Ziel in Lumen eingerichtet.
Die Images installieren keine Projektwerkzeuge auf dem Kubernetes-Host.

## Secret einmalig vorbereiten

Namespace und Secret gehören zu deiner neuen Installation. Der folgende Weg
erzeugt eine private lokale Datei; er schreibt keine Schlüssel in die Befehlszeile:

```sh
kubectl create namespace lumen-test
umask 077
python3 - <<'PY'
import os, secrets
fd = os.open('lumen-private.env', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, 'w') as f:
    for key in ('LUMEN_SECRET_KEY', 'LUMEN_SETUP_TOKEN', 'LUMEN_DB_PASSWORD'):
        f.write(key + '=' + secrets.token_urlsafe(48) + '\n')
PY
kubectl -n lumen-test create secret generic lumen-server --from-env-file=lumen-private.env
```

Vorhandene Schlüssel weiterverwenden, nicht bei jedem Upgrade neu erzeugen. Eine
Änderung des Datenbankpassworts im Secret ändert das Passwort einer vorhandenen
PostgreSQL-Datenbank nicht automatisch. `LUMEN_SECRET_KEY`, der Dienstschlüssel
unter dem App-PVC und die Datenbank gehören zusammen in die verschlüsselte
Administratorsicherung. Die lokale Datei niemals einchecken oder in Tickets kopieren.

## Werte und Installation

Als `lumen-values.local.yaml` speichern und Adressen anpassen:

```yaml
images:
  api: registry.example.org/mein-team/lumen-api:DEIN-COMMIT
  web: registry.example.org/mein-team/lumen-web:DEIN-COMMIT
  code: registry.example.org/mein-team/lumen-code:DEIN-COMMIT
server:
  origin: https://lumen.example.org
  # Optional für private App-Vorschauen:
  previewOrigin: https://preview.example.org
secrets:
  existingSecret: lumen-server
ingress:
  className: traefik
  tlsSecretName: lumen-tls
persistence:
  storageClass: ""
```

DNS zeigt auf deinen Ingress. Das TLS-Zertifikat muss den Hauptnamen und bei
aktivierter Vorschau `*.preview.example.org` abdecken. Der Vorschau-Ursprung
verwendet zwingend einen anderen Hostnamen. Ohne `previewOrigin` bleibt diese
Browser-Vorschau unkonfiguriert; andere Code-Funktionen bleiben verfügbar.
`imagePullSecrets` nimmt vorhandene Registry-Secrets auf. Die drei leeren
Lumen-Image-Werte sind bewusst Pflichtangaben: Das Chart verspricht keine
nicht veröffentlichte öffentliche Registry.

```sh
helm lint --strict deploy/charts/lumen-server -f lumen-values.local.yaml
helm template lumen deploy/charts/lumen-server -n lumen-test -f lumen-values.local.yaml
helm upgrade --install lumen deploy/charts/lumen-server -n lumen-test \
  -f lumen-values.local.yaml --wait --timeout 10m
helm test lumen -n lumen-test
```

Danach Lumen unter `server.origin` öffnen und mit dem einmaligen Setup-Token aus
deinem Secret einrichten. Für ein lokales HTTP-Testsystem ohne Ingress:
`server.origin=http://localhost:18080`, `server.cookieSecure=false`,
`ingress.enabled=false` und `kubectl -n lumen-test port-forward svc/lumen-web 18080:80`.
Für Zugriffe außerhalb von localhost HTTPS verwenden, insbesondere für Vault
und andere Browserfunktionen mit Secure-Context-Anforderung.

Der StorageClass muss dynamische ReadWriteOnce-PVCs und Dateirechte über fsGroup
unterstützen. Die Größen sind Betreiberwerte und lassen sich in `persistence`
anpassen. Weitere freigegebene Speicher/Provider werden mit `extraEnv` und bei
Dateisystemen `extraVolumes`/`extraVolumeMounts` an API und Worker angebunden.
Code erhält diese Server-Mounts und Schlüssel nicht. Verwaltete Einstellungen
werden über `server`/`secrets` geändert und dürfen nicht in `extraEnv` doppelt stehen.

API, Worker, Code und Web verwenden einen gemeinsamen Pod für ihre privaten
Loopback-Verbindungen und den einzigen Code-Controller. Datenbank und Backups
sind nur über interne Services erreichbar. Die NetworkPolicies begrenzen ihren
Zugang auf den App-Pod; dafür muss der CNI NetworkPolicy durchsetzen. Ressourcen,
Node-Auswahl und Tolerations sind über die entsprechenden Werte konfigurierbar.

## Upgrade, Rückweg und Entfernen

Vor einem Upgrade Datenbank, App-PVC samt Dienstschlüsseln, Backup-PVC und
Kubernetes-Secret konsistent und verschlüsselt sichern. Das Chart startet die
vorhandenen Servermigrationen; bestehende ungeklärte Altbestände werden dadurch
nicht automatisch übernommen. Für einen Image-Rückweg die vorherigen Digests
wieder einsetzen, sofern die Datenbankschemata kompatibel sind. `helm rollback`
ist kein Datenbank-Restore und kein PostgreSQL-Major-Upgrade-Werkzeug.

```sh
helm uninstall lumen -n lumen-test
```

Die PVCs bleiben durch `helm.sh/resource-policy: keep` bestehen. Zusätzlich
verhindern Argo-CD-Prune-/Delete-Annotationen deren automatische Entfernung.
Secret und PVCs nur nach einer separaten bewussten Datenentscheidung löschen.
Ein erneuter Release mit demselben Namen/Namespace verwendet diese PVCs wieder.

## Argo CD und lokale Prüfung

In Argo CD wird das Repository mit dem Pfad `deploy/charts/lumen-server` als
Helm-Quelle verwendet. Ein anpassbares Beispiel liegt unter
[`../examples/argocd-application.yaml`](../examples/argocd-application.yaml).
Secret und TLS-Zugang werden getrennt bereitgestellt. Die Anwendung synchronisiert
im Beispiel manuell; sie wird durch dieses Chart nicht in Argo CD registriert.

Die Chart-Tests verwenden nur Helm und PyYAML aus den Server-Abhängigkeiten:

```sh
python -m unittest discover -s deploy/charts/tests -v
helm lint --strict deploy/charts/lumen-server -f deploy/charts/tests/values.yaml
```

`LUMEN_HELM_BIN` kann auf eine eigene Helm-Binärdatei zeigen. Die Beispielwerte
unter `tests` sind ausschließlich Render-Fixtures, keine erreichbare Registry.
Die Abnahme vom 06.11.2026 verwendet Helm 4.3.1 und einen eigenen Kubernetes-
1.35.8-Testcluster mit Pod Security `restricted`: Erstinstallation, Web-/Auth-Test,
Notiz anlegen/lesen, nativer OpenCode-Start, Upgrade, Rollback und Uninstall/
Neuinstallation mit erhaltenen PVCs, Notiz und Schlüsseln. Ingress einschließlich
Vorschau/TLS wurde gegen die Kubernetes-API validiert; ein externer TLS-Ingress
und die CNI-spezifische NetworkPolicy-Durchsetzung gehören zur Zielcluster-Abnahme.
Grundlagen: [Helm Charts](https://helm.sh/docs/topics/charts/),
[Kubernetes-Persistenz](https://kubernetes.io/docs/concepts/storage/persistent-volumes/).
