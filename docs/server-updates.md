# Server-Updates

> Die voreingestellten Updatekanäle und Registry-Adressen gehören zu einem privaten Paketangebot, das noch nicht öffentlich ist. Wer selbst baut (`./lumen install --build`, siehe README des Repositorys), aktualisiert durch erneutes Bauen aus dem gewählten Quellstand; einen eigenen Kanal und eine eigene Registry gibt der Betreiber mit `--channel` und `--registry` an.

## Ziel und Vertrag

Ein Administrator kann unter **Einstellungen → Server → Updates** eine signierte
Version prüfen, vorab herunterladen und installieren. Die Modi sind Benachrichtigen,
Vorab herunterladen und Automatisch im gewählten täglichen UTC-Zeitfenster.
Standard ist Benachrichtigen. Eine laufende Aufgabe verschiebt die Installation.
Neue Versionen erscheinen einmal pro Release im vorhandenen Mitteilungseingang
der aktiven Serveradministratoren. Persönliche Zustellregeln und die Ruhezeit gelten
weiterhin. Nach einem fehlgeschlagenen Wechsel wird dieselbe Mitteilung aktualisiert.
Ein bewusster Rückwechsel ist keine Störung: Zur verlassenen Version bleibt keine
Mitteilung offen.

Bei jeder Installationsart, auch Helm oder ohne eingerichteten Update-Dienst, zeigt
dieselbe Seite unter „What’s new“ die englische Änderungsliste, die die installierte
Version mitbringt (`server/lumen_about.json`, neueste zuerst). Die Änderungen einer
noch nicht installierten Version stehen weiterhin in deren Release-Notiz.

Der Rust-Dienst `updater/` ist vom Anwendungsprozess und dessen Neustarts unabhängig.
Nur dieser Dienst erhält Docker-Zugriff. Der native Lumen-Dienst (`lumen-backend api`)
übersetzt die authentifizierten Verwaltungsaufrufe auf einen lokalen Unix-Socket. Er
erhält keine Registry-Zugangsdaten, keinen Signierschlüssel und keinen Docker-Socket.
Im API-Container prüft der Updater nur über `lumen-backend update-probe`
(Wartungsprotokoll, Statusantwort, laufende Arbeit); Python wird dafür nicht verwendet.

Veröffentlichungen verwenden `git.example.com/lumen/{server-api,server-web,code-runtime}`.
`lumen` ist die Paketorganisation, Forgejo die Plattform. Die Registry bleibt privat.
Ein Betreiber richtet den lesenden Paketbenutzer und den Ed25519-Vertrauensschlüssel
am Host ein. Das ist keine anonyme Downloadquelle.

## Installationstransaktion

1. HTTPS ohne Weiterleitungen; Ed25519-Signatur, Ablaufzeit, steigende Sequenz,
   vollständige Image-Gruppe und SHA-256-Verweise prüfen.
2. Alle Images mit separater privater Docker-Anmeldung herunterladen. Bis dahin
   bleiben laufende Dienste und Daten unverändert.
3. Die `compose.yaml` der Version aus ihrem API-Image lesen und mit den neuen
   Images, `.env` und `compose.override.yaml` prüfen. Passt das nicht zusammen,
   endet der Vorgang hier ohne Ausfall.
4. Öffentlichen Zugang schließen, aktive Aufgaben prüfen; bei Arbeit wieder öffnen
   und später erneut versuchen. Alle Dienste stoppen: die von Lumen ohne Zeitlimit,
   weitere mit ihrer `stop_grace_period`.
5. Daten, Datenbank, TLS-Zustand, Konfiguration und Schlüssel mit restic verschlüsselt
   sichern und die Sicherung prüfen. Kein Update ohne erfolgreiche Sicherung.
6. `compose.yaml` und Image-Verweise atomar ersetzen, alle Dienste außer dem
   öffentlichen Webzugang starten und deren Healthchecks sowie die tatsächliche
   HTTP-Anwendung prüfen.
7. Den geprüften Stand dauerhaft verbuchen, dann Schreibzugriffe und Webzugang öffnen.
   Dienste, die nur die verlassene Version hatte, werden entfernt.

Ein Abbruch vor dem erfolgreichen Abschluss führt beim Neustart zur Wiederaufnahme
des bisherigen Stands, mit dessen `compose.yaml` und Images. Nach einem
fehlgeschlagenen Kandidaten wird die geprüfte Sicherung bei geschlossenem Zugang
zurückgespielt. Dabei werden die Container
dieser Installation neu angelegt, damit abgebrochene Compose-Zwischenstände und
alte Verzeichniseinbindungen nicht übernommen werden. Nach erfolgreicher Installation
wird keine Sicherung automatisch über neue Benutzerdaten geschrieben. Ein späterer
Versionswechsel zurück ist nur bei identischer Datenvertragsnummer und identischem
PostgreSQL-Image erlaubt; andernfalls ist eine ausdrücklich geplante Wiederherstellung
erforderlich. Nach einem Abbruch beim Öffnen legt der Dienst nur Web und Worker
neu an und startet die Dienste; der bereits angenommene Datenstand bleibt bestehen. Auch ein fehlgeschlagener
Wiederanlauf kann nach Behebung der Ursache durch einen Neustart fortgesetzt werden.
Sicherungen werden nicht automatisch gelöscht.
Nach einem fehlgeschlagenen Update oder einem bewussten Rückwechsel bleibt die
betroffene Version für automatische Installation angehalten. Erst eine neue
Version oder ein ausdrücklicher manueller Versuch hebt diese Grenze auf.
Ist nach einem Rückwechsel die verlassene Version noch heruntergeladen, zeigt die
Seite für sie nur „Jetzt installieren“. Antwortet der Server während eines Wechsels
nicht, ist kein Schritt markiert, weil ihn dann niemand meldet.
Ein manueller Image-Wechsel am Host hebt den zuvor angezeigten Release-Nachweis
auf und schaltet automatische Installation aus. Die Images werden nicht still
als frühere signierte Version behandelt; der Betreiber wählt das Verhalten neu.

## Grenzen und Missbrauchsfälle

Socket: nur root und die UID der Lumen-API; zusätzliche Admin-/CSRF-Prüfung in der API.
Keine frei wählbaren Befehle, Dateipfade oder Downloadquellen über die Oberfläche.
Signierte Metadaten werden vor ihrer Verwendung erneut geprüft. Eine kopierte alte
oder veränderte Veröffentlichung wird abgewiesen. Unterprozessausgaben gelangen
nicht ins API-Ergebnis. Der letzte fehlgeschlagene Unterprozess hinterlegt eine
gekürzte Diagnose unter `updater/diagnostic.json` (nur am Host lesbar, Modus 0600).
Registry-Token, Basic-Anmeldung und Installationsgeheimnisse werden dabei entfernt.

Ein signiertes Release bestimmt die Einstellungen der Installation: Dienste,
Befehle, Einbindungen, Rechte und Werte stehen in der `compose.yaml` seiner Version,
und der privilegierte Dienst führt sie aus. Wer den Signierschlüssel und den
Update-Kanal in die Hand bekommt, kann damit den ganzen Rechner übernehmen. Der
Update-Dienst prüft Signatur und Digest, nicht den Inhalt der Datei. Er selbst wird
bewusst nur am Host ersetzt (`./lumen updates start`). Vor einem Wechsel prüft er, dass die installierte API das Wartungsprotokoll
unterstützt. Kandidaten werden vor dem Worker-Start ebenso geprüft. Die persistente
Wartungsmarkierung blockiert Schreibzugriffe und Worker auch nach einem Host-Neustart.
Kubernetes-Installationen bleiben unter ihrem vorhandenen Helm-/GitOps-Verwalter.
Der Docker-Dienst übernimmt dort keine konkurrierende Cluster-Verwaltung.

Externe Speicherziele werden nicht umgeschrieben. Die automatische Rückkehr setzt
voraus, dass Releases mit unveränderter Datenvertragsnummer dort keine inkompatiblen
Änderungen vornehmen. Ein solcher Wechsel benötigt eine eigene Betriebsfreigabe.

## Was ein Update mitbringt

Die Images und die Einstellungen der Installation. Beide liegen im Datenordner:
`images.env` und `compose.yaml`. Die `compose.yaml` ist die der installierten
Version; der Update-Dienst liest sie aus dem API-Image (`/app/compose.yaml`), dessen
Digest im signierten Release steht. Er hat keine eigene Fassung. „Zurück zu …“ bringt
die Einstellungen der vorherigen Version wieder, eine Wiederherstellung die zuletzt
gelaufenen. `./lumen` verwendet dieselbe Datei, auch aus einem älteren Paket.
`./lumen install` schreibt sie zusammen mit den Images (Selbstbau mit `--build`);
läuft ein Update-Dienst, übernimmt ein Paket weder Images noch Einstellungen.

Die `compose.yaml` im Datenordner nicht von Hand ändern: Das nächste Update ersetzt
sie. Eigenes gehört in `.env` und `compose.override.yaml`; beide schreibt der
Update-Dienst nie, und beide gelten bei jedem Start. Der Dienst ergänzt keine Werte
in `.env`: Eine neue Variable in der `compose.yaml` braucht dort einen Standardwert.

Nicht dabei sind der Update-Dienst selbst und das Skript `./lumen`. Eine neuere
Fassung kommt am Server mit dem Paket oder Quellstand:

```sh
./lumen updates start --directory /srv/lumen
```

`updates start` ersetzt einen angehaltenen oder anderen Update-Dienst und lässt
einen passenden laufen; während eines Updatevorgangs bricht es ab. Es verlangt die
`compose.yaml` im Datenordner (`./lumen install` legt sie an). Im Quellrepository
baut es das Image vorher (der Docker-Buildcache wird verwendet), im Paket lädt
Docker das neue Image mit der Anmeldung des Hosts (`docker login`). Nur den neueren
Stand nehmen: Ein älteres Paket ersetzt auch einen neueren Dienst.

Eine geänderte Einstellung eines benannten Volumes übernimmt Compose nicht, solange
das Volume besteht; das gilt für den Update-Dienst wie für `./lumen`.

### Eigene `compose.override.yaml`

Der Update-Dienst lädt `<Datenordner>/compose.override.yaml` wie `./lumen`; eigene
Einbindungen und Einstellungen bleiben bei Update, Rückwechsel und
Wiederherstellung erhalten. Der Dienst läuft in einem Container, der vom Host nur
den Datenordner sieht:

- Absolute Pfade verwenden; `~` und `${HOME}` zeigen dort woandershin.
- Dateien, die Compose selbst liest (`env_file`, `extends`), gehören in den Datenordner.
- Eigene zusätzliche Dienste hält er beim Wechsel an und startet sie wieder. Startet
  einer nicht, schlägt das Update fehl, und auch der Wiederanlauf kann scheitern.
- Container desselben Projektnamens, die weder in `compose.yaml` noch in der eigenen
  Datei stehen, entfernt ein Wechsel.
- Kann er die Datei nicht lesen oder passt sie nicht zur neuen Version, bricht das
  Update ab, bevor etwas angehalten wird.
- Fehlt beim Starten die Quelle einer Einbindung mit `create_host_path: false`,
  schlägt das Update fehl und auch die Wiederherstellung; der Zugang bleibt
  geschlossen, bis die Quelle wieder da ist und der Update-Dienst neu gestartet wurde.

## Umsetzung und Prüfung

### Einmalige Einrichtung auf dem Docker-Host

Den öffentlichen Ed25519-Schlüssel über einen getrennt geprüften Weg beziehen.
Der private Signierschlüssel bleibt ausschließlich bei der Release-Erstellung.

```sh
./lumen updates configure --directory /srv/lumen --public-key /private/lumen-release.pub
./lumen updates status --directory /srv/lumen
```

Der Dialog fragt Paketbenutzer und verborgenen Lesetoken ab. Im Quellrepository
wird das Updater-Image bei Bedarf gebaut; ein veröffentlichtes Containerpaket
enthält seinen festen Image-Verweis. Danach läuft der separate Container
`<Installationsname>-updater` mit Neustartregel. Seine Konfiguration liegt privat
unter `<Datenordner>/updater`, der Socket unter `<Datenordner>/updater-api`.
Der kurze Socketpfad innerhalb der Container ist `/run/lumen-updater/control.sock`;
auch lange Installationspfade funktionieren.

Standardkanal: `https://git.example.com/api/packages/lumen/generic/lumen-server/stable/release.json`.
Dies ist die vorgesehene Adresse, keine Behauptung einer bereits veröffentlichten
Version. Mit `--channel` und `--registry` kann der Betreiber eine andere eigene
Forgejo-Adresse bzw. Organisation einrichten. Registry und Kanal müssen denselben
Host verwenden. Git-Push-Zugang ersetzt keine geprüfte Paketberechtigung.

`updater/backup.key` zusammen mit der geschützten Konfiguration getrennt sichern.
Das lokale verschlüsselte Repository ist ein Rückweg für den Updatevorgang, kein
Ersatz für eine Sicherung auf einem anderen Datenträger. Keine automatische
Bereinigung: Speicherverbrauch und Aufbewahrung bleiben bewusst beim Betreiber.

Host-Befehle für den Fall einer nicht erreichbaren Weboberfläche:

```sh
./lumen updates check --directory /srv/lumen
./lumen updates download --directory /srv/lumen
./lumen updates install --sequence 42 --directory /srv/lumen
./lumen updates rollback --sequence 41 --directory /srv/lumen
```

Die Installation antwortet zunächst mit der Auftragsannahme; `updates status`
meldet den tatsächlichen Abschluss. Abgebrochene Transaktionen werden beim
Neustart des Updater-Containers wiederaufgenommen. Bei `recovery_failed` keine
manuelle Freigabe des Webzugangs erzwingen: Sicherung, freien Speicher und
Containerfehler am Host prüfen und den Updater danach neu starten.

### Private Releases erstellen

Alle Images einschließlich des Updaters bauen und prüfen, in die private Registry
übertragen und ihre tatsächlichen SHA-256-Digests ermitteln. Das bestehende
Paketwerkzeug nimmt jetzt zusätzlich `--updater-image` entgegen. Signierte
Kanalmetadaten entstehen mit den folgenden zusätzlichen Angaben:

```sh
python3 deploy/container_release.py --output /private/release-42 \
  --api-image git.example.com/lumen/server-api@sha256:API_DIGEST \
  --web-image git.example.com/lumen/server-web@sha256:WEB_DIGEST \
  --code-runtime-image git.example.com/lumen/code-runtime@sha256:CODE_DIGEST \
  --updater-image git.example.com/lumen/server-updater@sha256:UPDATER_DIGEST \
  --version 1.2.0 --sequence 42 --schema 1 --expires UNIX_ZEITPUNKT \
  --notes-file /private/release-notes.txt --signing-key /private/release.key
```

Das REST-Abbild der Sicherung (`rest-server`, fester Digest in
`deploy/container_release.py`) wird in dieselbe Registry übertragen wie die
Lumen-Images; eine Anmeldung genügt für alle. Ein signiert erstelltes Paket
enthält seine eigene Releasekennung (`installed-release.json`). Damit kennt der
Update-Dienst den installierten Stand und bietet schon nach dem ersten Update
den Rückweg an.

Die Platzhalter müssen echte geprüfte Digests bzw. einen zukünftigen UTC-Zeitpunkt
enthalten. Jede Änderung erhält eine höhere Sequenz, auch ein erneutes Release
derselben sichtbaren Version. `schema` bezeichnet die rückwärtskompatible
Datenvertragsgruppe. Bei inkompatiblen Datenänderungen erhöhen; die frühere
Nummer nicht nur für einen bequemeren Rollback beibehalten.

Die signierte `release.json` über Forgejos private Generic Package Registry als
`lumen-server/stable/release.json` veröffentlichen. Das quellfreie Paket enthält
daneben seine eigene Dateiliste und Prüfsummen. Erst nach Container-, Funktions-
und Wiederherstellungsprüfungen signieren. Leser bekommen keine Schreibrechte.

Der alte Quellarchiv-Updater samt separater Host-Weboberfläche wurde durch diesen
Weg ersetzt. Der eigenständige Export/Restore älterer Installationen über
`deploy/recovery.py` bleibt separat; es werden keine alten Daten automatisch
übernommen oder gelöscht.

Quellen: `updater/src/` (Rust-Laufzeit), `deploy/container/compose.yaml`
(Einstellungen; `deploy/Dockerfile` legt sie ins API-Image),
`rust/src/server_updates.rs` (Admin-Brücke, Wartungssperre und Mitteilung),
`web/src/server-updates.tsx` (bestehende Panorama-Einstellungen),
`deploy/container/updates` (Host-Einrichtung), `deploy/Dockerfile.updater` (Image).

```sh
cargo test --locked --manifest-path updater/Cargo.toml
cargo clippy --locked --manifest-path updater/Cargo.toml --all-targets -- -D warnings
python -m pytest tests/test_rust_server_updates.py tests/test_container_release.py
python -m pytest tests/test_source_installer.py
npm --prefix web run build
```

Abnahme: ungültige Signatur, alte Sequenz, falscher Digest, fehlende Anmeldung,
nichtadministrativer Zugriff, parallele Aufträge, aktive Arbeit, erfolgreiche
Installation, fehlgeschlagener Start und Prozessabbruch mit Wiederherstellung.
Browserprüfung im vorhandenen Panorama-Layout einschließlich schmaler Ansicht.

Eine Veröffentlichung erfordert zusätzlich die normalen Release- und
Sicherheitsprüfungen. Eine gültige Signatur allein ist kein CVE-Prüfergebnis.
