# Server-Updates

## Ziel und Vertrag

Ein Administrator kann unter **Einstellungen → Verwaltung → Serverupdates** eine signierte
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

Ein Release-Paket bringt die Adresse seines Kanals, die Registry seiner Images und den
öffentlichen Prüfschlüssel mit (`update-source.json`, `release.pub`). Der Kanal ist
öffentlich: Der Update-Dienst liest die signierte `release.json` und lädt die Images
ohne Anmeldung. Die Signatur bleibt Pflicht; ohne den Prüfschlüssel wird nichts
eingerichtet und nichts installiert. Wer einen eigenen oder privaten Kanal verwendet,
nennt Kanal, Registry und Schlüssel selbst und meldet sich nur dann an (unten).

## Installationstransaktion

1. HTTPS ohne Weiterleitungen; Ed25519-Signatur, Ablaufzeit, steigende Sequenz,
   vollständige Image-Gruppe und SHA-256-Verweise prüfen.
2. Alle Images herunterladen, bei einem privaten Kanal mit der eigenen Docker-Anmeldung
   des Update-Dienstes. Bis dahin bleiben laufende Dienste und Daten unverändert.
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
   Dienste, die nur die verlassene Version hatte, werden entfernt, ebenso Images, die
   weder die laufende noch die vorherige Version verwendet.
8. Den [Update-Dienst selbst](#der-update-dienst-erneuert-sich-selbst) erneuern, wenn
   die Version einen anderen mitbringt.

Ein Abbruch vor dem erfolgreichen Abschluss führt beim Neustart zur Wiederaufnahme
des bisherigen Stands, mit dessen `compose.yaml` und Images. Die Seite nennt dann den
Grund: durch einen Neustart unterbrochen, nicht gesund gestartet oder Sicherung nicht
gelungen. Nach einem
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
Update-Dienst prüft Signatur und Digest, nicht den Inhalt der Datei. Dass er auch
seinen eigenen Nachfolger aus demselben Release nimmt, gibt dem Schlüssel deshalb
nichts, was er nicht schon hat. Vor einem Wechsel prüft er, dass die installierte API das Wartungsprotokoll
unterstützt. Kandidaten werden vor dem Worker-Start ebenso geprüft. Die persistente
Wartungsmarkierung blockiert Schreibzugriffe und Worker auch nach einem Host-Neustart.
Kubernetes-Installationen bleiben unter ihrem vorhandenen Helm-/GitOps-Verwalter.
Der Docker-Dienst übernimmt dort keine konkurrierende Cluster-Verwaltung.

Externe Speicherziele werden nicht umgeschrieben. Die automatische Rückkehr setzt
voraus, dass Releases mit unveränderter Datenvertragsnummer dort keine inkompatiblen
Änderungen vornehmen. Ein solcher Wechsel benötigt eine eigene Betriebsfreigabe.

## Was ein Update mitbringt

Alles, was eine Version ändert: die Images, die Einstellungen der Installation, den
Update-Dienst und die beiden Programme am Server (`lumen`, `updates`). Nach **Jetzt
installieren** ist dafür kein Terminal nötig. Images und Einstellungen liegen im
Datenordner: `images.env` und `compose.yaml`. Die `compose.yaml` ist die der installierten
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

### Der Update-Dienst erneuert sich selbst

Das signierte Release nennt unter `images.updater` den Update-Dienst seiner Version,
mit Digest und aus derselben Registry. Weicht er vom laufenden ab, geschieht nach
dem Öffnen der neuen Version, ohne weiteren Klick:

1. Der laufende Dienst startet den neuen daneben (`<Installationsname>-updater-next`).
   Mit welchen Optionen er läuft, bestimmt das neue Image selbst.
2. Der neue prüft Datenordner, Einstellungen und Sicherungsprogramm und meldet
   sich bereit.
3. Erst dann gibt der alte die Sperre frei. Der neue übernimmt, entfernt den alten
   und heißt wie er.
4. Er schreibt die Programme `lumen` und `updates` seiner Version in den Paketordner
   (`/srv/lumen`) und merkt sich dort sein Image (`updater.image`). Das macht ein
   kurzlebiger Container ohne Netz und ohne Docker-Socket, der nur diesen Ordner
   sieht. Prüfschlüssel und Update-Quelle im Paket werden nie geschrieben.

Wird der neue nicht bereit, bleibt der alte, und die Seite sagt das; die neue Version
von Lumen läuft trotzdem, und das nächste Update versucht es wieder. Nach einem
Stromausfall starten beide; wer die Sperre bekommt, ist der Dienst, räumt den anderen
weg und holt die Erneuerung nach. „Zurück zu …“ bringt nie einen älteren
Update-Dienst. Ein Release ohne `images.updater` lässt den laufenden, wie er ist.

**Einmal von Hand:** Ein Update-Dienst von v2026.12.1 kann sich noch nicht erneuern.
Er installiert die neue Version von Lumen wie gewohnt, und die Seite sagt dann, was
fehlt. Den Installationsbefehl aus dem README einmal am Server ausführen (er lässt
Daten und Schlüssel in Ruhe) bringt den neuen Dienst; danach ist nie wieder ein
Terminal nötig. Ohne diesen Schritt ginge es nur, wenn ein Release einem seiner
Dienste Docker-Zugriff gäbe; den hat ausschließlich der Update-Dienst.

Ein im Quellrepository gebauter Dienst schreibt nichts in den Quellbaum.

Von Hand ersetzt `updates start` einen angehaltenen oder anderen Update-Dienst und
lässt einen passenden laufen; während eines Updatevorgangs bricht es ab. Es verlangt
die `compose.yaml` im Datenordner (`./lumen install` legt sie an). Im Quellrepository
baut es das Image vorher (der Docker-Buildcache wird verwendet), im Paket lädt
Docker das Image (bei einer privaten Registry mit der Anmeldung des Hosts,
`docker login`). Nur den neueren Stand nehmen: Ein älteres Paket ersetzt auch einen
neueren Dienst.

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

### Einrichtung auf dem Docker-Host

Aus einem Release-Paket genügt ein Befehl, ohne Frage und ohne Anmeldung:

```sh
./lumen updates start --directory /srv/lumen
./lumen updates status --directory /srv/lumen
```

Er richtet den Update-Dienst mit Kanal, Registry und Prüfschlüssel des Pakets ein und
startet ihn. Ein veröffentlichtes Containerpaket enthält auch den festen Image-Verweis
des Dienstes; im Quellrepository wird das Image bei Bedarf gebaut, dort bringt nichts
einen Kanal mit, und alles wird wie unten genannt (`--channel`, `--registry`,
`--public-key`). Danach läuft der separate Container `<Installationsname>-updater` mit
Neustartregel. Seine Konfiguration liegt privat unter `<Datenordner>/updater`, der
Socket unter `<Datenordner>/updater-api`. Der kurze Socketpfad innerhalb der Container
ist `/run/lumen-updater/control.sock`; auch lange Installationspfade funktionieren.

Der Schlüssel im Paket ist der öffentliche Teil (eine PEM-Datei mit einem Ed25519-Schlüssel).
Der private Signierschlüssel bleibt ausschließlich bei der Release-Erstellung. Wer dem
Paket nicht traut, bezieht den Schlüssel über einen getrennt geprüften Weg und gibt ihn
mit `--public-key` an: Was der Betreiber nennt, geht dem Paket vor.

Eigener Kanal, eigene Registry:

```sh
./lumen updates configure --directory /srv/lumen \
  --channel https://updates.example.org/stable/release.json \
  --registry images.example.org/lumen --public-key /pfad/release.pub
```

Der Kanal wird ohne Weiterleitungen gelesen und muss HTTPS verwenden. Die Registry hat
die Form `Rechnername/Name`; sie darf auf einem anderen Rechner liegen als der Kanal.

Privater Kanal: `--login` fragt einmal am Host nach dem Paketbenutzer und einem
verborgenen Lesetoken (nur in einem Terminal). Beides liegt privat in
`<Datenordner>/updater/config.json`, wird nur für Kanal und Image-Abruf verwendet und
fehlt in jeder Ausgabe. Mit Anmeldung müssen Registry und Kanal denselben Rechnernamen
haben, damit die Zugangsdaten an keinen Fremden gehen; ohne Anmeldung gilt die Regel
nicht. Ein Zugang mit Schreibrechten gehört nicht hierher, lesen genügt. Ein späteres
`updates configure` ohne `--login` ersetzt die Anmeldung durch keine.

`updater/backup.key` zusammen mit der geschützten Konfiguration getrennt sichern.
Das lokale verschlüsselte Repository ist ein Rückweg für den Updatevorgang, kein
Ersatz für eine Sicherung auf einem anderen Datenträger. Sicherungen werden nicht
bereinigt: Ihr Speicherverbrauch und ihre Aufbewahrung bleiben bewusst beim Betreiber.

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

### Releases erstellen

Alle Images einschließlich des Updaters bauen und prüfen, in die Registry übertragen
und ihre tatsächlichen SHA-256-Digests ermitteln. Das Paketwerkzeug bekommt die
Kanaladresse und den öffentlichen Schlüssel als Eingabe; das sind die einzigen Stellen
dieser Werte, im Quellcode steht keine Adresse:

```sh
python3 deploy/container_release.py build --output /pfad/release-42 --registry images.example.org/lumen \
  --photo-models /pfad/fotomodelle --channel https://updates.example.org/stable/release.json \
  --public-key /pfad/release.pub --deny /pfad/sperrliste.txt
```

Das Paket enthält dann `update-source.json` (Kanal und Registry der Images) und
`release.pub`. Signierte Kanalmetadaten und das Paket mit seiner Releasekennung entstehen
danach mit den Digests der übertragenen Images und dem privaten Schlüssel, der nie in ein
Paket oder Abbild gelangt (`--channel` und `--public-key` immer zusammen):

```sh
python3 deploy/container_release.py --output /pfad/release-42 \
  --api-image images.example.org/lumen/lumen-server-api@sha256:API_DIGEST \
  --web-image images.example.org/lumen/lumen-server-web@sha256:WEB_DIGEST \
  --code-runtime-image images.example.org/lumen/lumen-code-runtime@sha256:CODE_DIGEST \
  --rest-image images.example.org/lumen/lumen-rest-server@sha256:REST_DIGEST \
  --updater-image images.example.org/lumen/lumen-server-updater@sha256:UPDATER_DIGEST \
  --channel https://updates.example.org/stable/release.json --public-key /pfad/release.pub \
  --version 1.2.0 --sequence 42 --schema 1 --expires UNIX_ZEITPUNKT \
  --notes-file /pfad/release-notes.txt --signing-key /pfad/release.key
```

Das Abbild der Sicherung (`lumen-rest-server`) baut `build` wie die anderen; es wird in
dieselbe Registry übertragen, und sein Digest kommt mit `--rest-image`. Alle Images einer
Veröffentlichung, auch das der Sicherung und der Updater, müssen aus der Registry des
API-Images stammen. Das Datenbank-Abbild nennt das Werkzeug selbst: die unveränderte Kopie
von PostgreSQL in dieser Registry (Kopf von `deploy/container_release.py`). Das Paket
entsteht wie bei `build` aus einem sauberen Export von `HEAD` (Quellhinweis mit der Zeile
`Revision:`); das Werkzeug bricht ab, wenn der Baum nicht sauber ist oder ein auf diesem
Rechner vorhandenes Image aus einer anderen Revision gebaut wurde (Etikett
`org.opencontainers.image.revision`; fehlende Images werden genannt und nicht geprüft). Ein signiert erstelltes Paket
enthält seine eigene Releasekennung (`installed-release.json`). Damit kennt der
Update-Dienst den installierten Stand und bietet schon nach dem ersten Update
den Rückweg an.

Die Platzhalter müssen echte geprüfte Digests bzw. einen zukünftigen UTC-Zeitpunkt
enthalten. Jede Änderung erhält eine höhere Sequenz, auch ein erneutes Release
derselben sichtbaren Version. `schema` bezeichnet die rückwärtskompatible
Datenvertragsgruppe. Bei inkompatiblen Datenänderungen erhöhen; die frühere
Nummer nicht nur für einen bequemeren Rollback beibehalten.

Die signierte `release.json` unter der Kanaladresse veröffentlichen, die das Paket
nennt; der Kanal liefert sie ohne Weiterleitung aus. Das quellfreie Paket enthält
daneben seine eigene Dateiliste und Prüfsummen. Erst nach Container-, Funktions-
und Wiederherstellungsprüfungen signieren. Wer die Kanalseite pflegt, braucht
Schreibrechte dort, kein Leser und kein Update-Dienst.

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

Abnahme: ungültige Signatur, alte Sequenz, falscher Digest, falscher Prüfschlüssel,
abgewiesene Anmeldung eines privaten Kanals, nichtadministrativer Zugriff, parallele Aufträge, aktive Arbeit, erfolgreiche
Installation, fehlgeschlagener Start und Prozessabbruch mit Wiederherstellung.
Browserprüfung im vorhandenen Panorama-Layout einschließlich schmaler Ansicht.

Eine Veröffentlichung erfordert zusätzlich die normalen Release- und
Sicherheitsprüfungen. Eine gültige Signatur allein ist kein CVE-Prüfergebnis.
