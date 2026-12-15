# Lumen Server installieren und betreiben

Der gemeinsame Installer unterstützt selbst gebaute Images sowie feste
Releasepakete. Docker ist der Standard für einen einzelnen Linux-x86_64-Host;
Kubernetes verwendet dasselbe Programm mit dem vorhandenen Helm-Chart.
Die Anwendung und ihre Datenverträge bleiben identisch. Die Meldungen von `./lumen` und `./lumen updates` erscheinen
auf Deutsch, wenn `LC_ALL`, `LC_MESSAGES` oder `LANG` (die erste nicht leere) mit `de` beginnt, sonst auf Englisch.
Die Hinweise nennen den Befehl so, dass er dort geht, wo er erscheint: im Quellbaum als `./lumen …`, im installierten Paket
(Standard `/srv/lumen`, nur für den Administrator lesbar) als `sudo /srv/lumen/lumen …`.

## Updates über Lumen

Unter **Einstellungen → Verwaltung → Serverupdates** prüfen, herunterladen und mit Sicherung
installieren. Ein Klick bringt alles, was die neue Version ändert, auch den
Update-Dienst selbst und die Programme `lumen` und `updates` am Server. Der
Installationsbefehl aus dem README schaltet den Update-Dienst ein; wer das Paket selbst
entpackt oder aus dem Quellbaum installiert, führt dafür einmalig `./lumen updates start`
aus (bei einem eigenen Datenordner `--directory` ergänzen). Der Dienst wird mit dem
Kanal, der Registry und dem Prüfschlüssel des Pakets eingerichtet, ohne Frage und ohne
Anmeldung. Er überlebt Neustarts der Anwendung. Automatische Installation ist zunächst
ausgeschaltet. Einen eigenen oder privaten Kanal richtet
`./lumen updates configure` ein. [Einrichtung und Rückweg](../../docs/server-updates.md);
[was ein Update mitbringt](../../docs/server-updates.md#was-ein-update-mitbringt).

Kubernetes bleibt unter Helm/GitOps-Verwaltung; dort wird kein Docker-Updater
mit zusätzlichen Clusterrechten installiert.

## Einfache Installation aus dem Repository

Voraussetzungen: Linux x86_64 mit mindestens zwei Prozessorkernen, AVX2 und
Kern 6.12 oder neuer (Landlock ABI 6), Docker Engine, Docker Compose und zum Selberbauen
Docker Buildx (Ubuntu: `docker-buildx`), Zugriff auf den lokalen Docker-Dienst und
Internet für öffentliche Build-Abhängigkeiten. Vor
dem Laden oder Bauen prüft der Installer Kernzahl, AVX2 und den Linux-Kern. Python und Node
müssen auf dem Host nicht installiert sein.

```sh
./lumen install --build
```

Der Ablauf zeigt seine Schritte, baut API, Web und Code, erzeugt einmalig private
Schlüssel und wartet auf die Dienste. Anschließend prüft er die tatsächliche
Webseite und öffnet den privaten Einrichtungslink. Ohne grafische Sitzung oder
mit `--no-open` wird nur der Link angezeigt. Er enthält den Einrichtungscode im
URL-Fragment; nicht teilen oder in Tickets kopieren. Nach der ersten Anmeldung
ist die Administratoreinrichtung gesperrt.

Standardadresse: **http://localhost:18080**. Standarddaten:
`${XDG_DATA_HOME:-$HOME/.local/share}/lumen-server/instance`.
HTTP ist ausschließlich mit einer lokalen Bind-Adresse erlaubt. Der Installer
öffnet dafür keinen unverschlüsselten Zugriff auf andere Geräte.

```sh
./lumen install --build --directory /srv/lumen --no-open
```

Ein neuer Datenordner muss leer sein. Fremde Bestände, Symlinks und veränderte
private Konfiguration werden abgewiesen. Eine bestehende Installation verwendet
weiter ihre Schlüssel und Daten. Die versionierten Image-Verweise liegen in `images.env`
im privaten Datenordner; spätere Änderungen eines Docker-Tags wechseln eine
laufende Installation nicht still auf ein anderes Image. Daneben liegt die
`compose.yaml` der installierten Version; `install` schreibt sie zusammen mit den
Images, nicht von Hand ändern. Eigenes gehört in `.env` und `compose.override.yaml`.

Der API-Build enthält vorhandene Medien- und KI-Laufzeiten und belegt mehrere
GiB. Der Installer zeigt den verfügbaren Docker-Speicher; der tatsächliche Platz-
und Zeitbedarf hängt von Buildcache, Modellen und Docker-Dateisystem ab. Er
bereinigt keine fremden Images, Container, Caches oder Datenträger.

## Betrieb und neue Quellstände

```sh
./lumen status
./lumen logs
./lumen stop
./lumen start
./lumen link
```

Bei abweichendem Datenordner jedes Mal `--directory /srv/lumen` ergänzen.
Start und Stop löschen keine Daten und bauen keine Images. Wurde ein Dienst von
Hand angehalten oder neu gestartet und haben dadurch `worker` oder `code-runtime`
das Netz von `api` verloren, startet `./lumen start` alle Dienste neu, auch die
Datenbank. `install --build`
baut dagegen den aktuellen Quellstand und startet damit die gewählte Installation.
Die vorherigen Image-Verweise bleiben in `images.previous.env`; das ist kein
Datenbank-Backup und kein automatischer Daten-Rollback. Vor Updates die privaten
Schlüssel, App-Daten und einen konsistenten Datenbankstand verschlüsselt sichern.

Der frühere Aufruf `./install-source.sh` führt
zum selben Ablauf. Für automatisierte Aufrufe stehen `--no-open` und explizite
Werte zur Verfügung. Bei Fehlern meldet der Installer keinen erfolgreichen Start;
angelegte Daten bleiben für Diagnose und Wiederaufnahme erhalten.

## Von anderen Geräten erreichbar machen

```sh
./lumen install --build --directory /srv/lumen \
  --origin https://lumen.example.org --bind 0.0.0.0 --email admin@example.org
```

DNS muss auf diesen Host zeigen; der HTTPS-Port muss erreichbar sein. Eine
bestehende Installation behält ihre gespeicherte Adresse. Ein Adresswechsel ist
kein normaler Neustart und benötigt eine geprüfte Umstellung.

Ohne eigene Domain genügt die IP-Adresse des Servers; das Zertifikat stellt Lumen
selbst aus, ohne `--email`:

```sh
./lumen install --build --directory /srv/lumen --origin https://192.168.1.20
```

Ohne `--email` verwendet der direkte Docker-Betrieb eine lokale Zertifizierungsstelle,
und der Browser warnt, bis ein Gerät ihr vertraut. Dafür braucht es kein Terminal auf
dem Server: Die Einrichtung und die Anmeldung führen zu **Dieses Gerät einrichten**
(`/geraet-einrichten`). Dort lädt das Gerät das öffentliche Zertifikat und findet die
Schritte für Windows, macOS, Linux, Android und iPhone/iPad. Der Webserver gibt unter
`/lumen-server-ca.crt` nur diese eine Datei heraus. Am Ende der Installation steht ihr
SHA-256-Fingerabdruck zum Vergleichen. Wer die Datei auf dem Server selbst braucht,
etwa für `--ca-file` des Connectors, bekommt sie mit `./lumen certificate`. Mit
`--email` (öffentliches Zertifikat) gibt es weder die Seite noch die Adresse.

Die Zertifikatsprüfung wird nicht abgeschaltet. Für localhost ist der einfache
HTTP-Standardweg vorgesehen. Datenbank und Code-Controller werden nicht als
öffentliche Ports freigegeben. OpenCode erhält die eigene Arbeitsfassung und
sein privates Profil; Builds/Tests verwenden das in Lumen eingerichtete SSH-Ziel.
Kein Docker-Socket wird in Anwendung oder Code-Runtime eingebunden.

## Vorhandenes Kubernetes verwenden

Zusätzlich werden `kubectl` und Helm benötigt. Der Installer legt selbst keinen
Cluster an und ändert nicht den gespeicherten aktuellen Kontext.

Für einen vorhandenen lokalen Kind-Cluster:

```sh
./lumen install --build --kubernetes --context kind-mein-cluster
```

Die Images werden gebaut und automatisch in den ausgewählten Cluster geladen.
Der Helm-Release heißt standardmäßig `lumen-server`, der Namespace `lumen-test`.
Mit `--name` und `--namespace` sind beide wählbar. Nach Installation und Helm-Test
stellt der Installer die lokale Verbindung zu `http://localhost:18080` her und
öffnet die Einrichtung. Dieser Aufruf hält die Verbindung im Terminal offen.
Strg+C beendet nur den lokalen Zugang; die Installation läuft im Cluster weiter.

Andere Cluster benötigen eine vom Betreiber erreichbare Registry:

```sh
./lumen install --build --kubernetes --context mein-cluster \
  --registry registry.example.org/mein-team --values lumen-values.local.yaml
```

Vorher gegebenenfalls mit `docker login` anmelden. Es werden ausschließlich die
selbst gebauten Images dort bereitgestellt; GHCR oder eine interne Lumen-Registry
sind keine Voraussetzung. Die Tags enthalten den Image-Hash, damit ein neues
Build automatisch den passenden Kubernetes-Rollout auslöst. Die Values-Datei ist
optional und wird an das vorhandene Helm-Chart übergeben, etwa für Ingress, TLS,
StorageClass oder Ressourcen. `--origin` setzt bei HTTPS den Ingress aktiv.
Eine Registry-Anmeldung für die Cluster-Nodes bleibt Sache des Betreibers
(`imagePullSecrets` im Chart). Die DNS-/TLS-Erreichbarkeit einer externen Domain
wird dadurch nicht automatisch eingerichtet.

```sh
./lumen status --kubernetes --context mein-cluster
./lumen logs --kubernetes --context mein-cluster
```

Details zu PVCs, automatischen Secrets, Upgrades und Entfernen:
[Helm-Chart](../charts/lumen-server/README.md). Eine vorhandene Datenablage wird
auch hier nicht automatisch übernommen.

## Fertiges Installationspaket

Ohne Selbstbau installiert der Befehl aus dem README des Repositorys ein geprüftes Paket mit festen Image-Digests, dem
Startskript, den Lizenzen, dem Prüfschlüssel und der Adresse des Update-Kanals. Er legt es unter `/srv/lumen` ab, installiert
bei Bedarf Docker aus Ubuntu und führt die folgenden Schritte aus. Mit einem schon entpackten Paket geht dasselbe von Hand:

```sh
./lumen check                                   # Prozessor, AVX2 und Kern prüfen; braucht kein Docker
./lumen install --origin https://192.168.1.20   # statt der IP-Adresse eine eigene Domain mit --email möglich
./lumen updates start
```

Die Images stehen mit festem Digest in `images.env`; Docker lädt sie anonym aus der Registry, die in `update-source.json`
steht. Die Datenbank ist dort eine unveränderte Kopie des offiziellen PostgreSQL-Images. Ohne `--directory` liegen die Daten
im Ordner `instance` neben dem Startskript. `--build` gibt es nur im Quellrepository. Die Prüfregeln sind dieselben wie
beim Selbstbau.
