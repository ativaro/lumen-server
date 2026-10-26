# Lumen Server · Containerpaket

Dieses Paket startet eine vollständige Lumen-Installation aus festen geprüften
Container-Images. Es enthält keinen Quellcode-Build. Benötigt werden ein lokaler
Linux-x86_64-Docker-Host mit Docker Compose (Volume-Subpfade und gemeinsame Container-Netzwerkumgebung) und eine POSIX-Shell. Dieses erste
Paket unterstützt reguläre UID-Zuordnungen; Rootless Docker und ARM sind nicht
qualifiziert. Die KI-Sandbox benötigt einen passenden Linux-Kernel (Landlock ABI6+),
die gebündelte Bedeutungssuche AVX2. Die Code-Ausführung verwendet reguläre getrennte Container mit RuntimeDefault.
Ein vertrauenswürdiger Controller darf über den lokalen Docker-Socket ausschließlich
feste Projektvorlagen starten. Dieser Socket verleiht Host-Verwaltungsrechte und
gehört nur in diesen Controller, niemals in API, OpenCode oder Apps. Der Launcher
ermittelt dafür die lokale Socket-Gruppe; keine manuelle Rechteöffnung nötig.
OpenCode erhält nur die Arbeitsfassung und das aktuelle private Gesprächsprofil.
Builds, Tests und App-Server laufen getrennt davon, im Planmodus mit schreibgeschützten
Projektdateien. Weder Projekte noch Controller erhalten DB-/Anbieter-/Serverhauptschlüssel.
Der interne Controller-Schlüssel liegt unter app/code-runtime, Projektdateien unter
app/code-projects. Beide gehören zur App-Datensicherung. Es werden weder verschachtelte
Container noch Bubblewrap, Unconfined-Profile oder Host-Sysctl-Ausnahmen benötigt.
Prozessprotokolle rotieren im Projekt-Datenordner (standardmäßig16MiB je
Ausführungscontainer, siebenTage für beendete Protokolle); sie füllen keine
Systemdisk und werden nicht im Controller verdoppelt. LOG_BYTES/RETENTION_DAYS
werden mit LUMEN_CODE_ vorangestellt konfiguriert. Große Diffs werden abschnittsweise
gelesen oder vollständig als Patch heruntergeladen; Git lässt sich abbrechen.

Die Betreiberwerte LUMEN_CODE_MEMORY_BYTES, LUMEN_CODE_CPUS und LUMEN_CODE_PIDS
bestimmen die Kapazität pro Ausführungscontainer. Sie sind keine Datei-/Projektgrößenlimits.

Das vollständige API-Image belegt entpackt rund 5,7 GiB, einschließlich der
vorhandenen Medien- und KI-Laufzeiten. Zusätzlichen Platz für Docker, Updates und
eigene Daten einplanen. Die gemeinsame Bedeutungssuche ist bereits enthalten und
bleibt nach dem Start im Speicher; Datenbank und Auftragsdienst kommen hinzu.

## Start

Für die private Installation ist der [geprüfte Einzeiler](../../docs/private-install.md)
der vorgesehene Einstieg. Er fragt den Forgejo-Lesetoken einmal ab, prüft Installer
und Paket und meldet die Registry nur vorübergehend an. Eine vorhandene Docker-
Anmeldung wird nicht verändert. Der Installer benötigt Bash; der Launcher im
entpackten Paket verwendet eine POSIX-Shell.

Die folgenden `./lumen`-Beispiele gelten für ein bereits vertrauenswürdig bezogenes,
entpacktes Paket, dessen feste Registry-Images erreichbar sind. Bei diesem manuellen
Weg Archivhash vor dem Entpacken prüfen und den Datenpfad ausdrücklich wählen.
Der Einzeiler verwaltet das Paket unter `releases/` und erstellt einen separaten
Starter, der den gewählten Datenpfad bereits kennt.
Der Assistent fragt nach Webadresse, Datenordner und optional einer E-Mail für ein
öffentliches HTTPS-Zertifikat. Ohne E-Mail verwendet Lumen eine lokale CA.

Für eine reproduzierbare Installation ohne Eingabefragen:

```
./lumen install --origin https://localhost:18443 --directory /srv/lumen --name lumen-server
```

Für eine öffentliche Domain zusätzlich `--bind 0.0.0.0 --email admin@example.org`.
Die Domain muss auf den Host zeigen und deren gewählter HTTPS-Port erreichbar sein.
Standardmäßig ist localhost ausschließlich lokal erreichbar. Bestehende Reverse-
Proxys müssen Webadresse und TLS-Verbindung passend weiterreichen; keine direkte
API-/Datenbankfreigabe hinzufügen.

Der gewählte Datenordner muss bei der ersten Vorbereitung leer, lokal und dauerhaft
verfügbar sein. Darin liegen private Installationsschlüssel und die getrennten
Unterordner für Datenbank, App-Daten, Sicherungen, Dienstschlüssel und HTTPS.
Vorhandene fremde Installationen werden nicht übernommen. Wiederholtes Starten
verwendet dieselben Schlüssel. Geänderte private Konfiguration wird nicht ersetzt.
Ein kopierter oder verschobener Datenordner wird abgewiesen; ein Umzug benötigt
eine geprüfte Wiederherstellung. Ein bereits verwendeter Installationsname darf
keine andere Datenablage verwalten.
Installationsordner und Zugriff auf Docker gehören ausschließlich dem Betreiber.

## Browser einrichten

Nach erfolgreichem Start wird ein geschützter Einrichtungslink ausgegeben. Er ist
nur für den Besitzer bestimmt und enthält den Einrichtungscode im URL-Fragment.
Nicht teilen oder in Tickets kopieren. Der Browser entfernt ihn aus der Adresse;
nach dem ersten Administratorkonto ist die Konto-Ersteinrichtung gesperrt.
Anschließend führt Lumen durch KI, Speicher und Geräte. Diese Schritte können
später ergänzt werden; ihr Fortschritt bleibt kontogebunden auf dem Server.

Bei lokalem HTTPS zunächst die öffentliche CA exportieren und auf den verwendeten
Geräten vertrauen: `./lumen certificate > lumen-server-ca.crt`. Nur dieses öffentliche
Zertifikat weitergeben, niemals CA-Schlüssel oder den privaten Installationsordner.
Die Browserwarnung nicht durch Abschalten der TLS-Prüfung umgehen.

Zusätzliche Datenträger/NAS müssen vom Betreiber gezielt bereitgestellt werden,
bevor Lumen darauf zugreifen kann. S3-Ursprünge werden administrativ freigegeben.
Danach verwendet der Browser die bestehende geführte Speicherprüfung. Ein fehlendes
optionales Ziel wird nicht still durch einen neuen lokalen Bestand ersetzt.

Solche erweiterten Betreiberangaben liegen in `compose.override.yaml` im privaten
Datenordner. Der Launcher liest sie zusätzlich zur unveränderten Paketkonfiguration.
Beispiel für einen freigegebenen S3-Ursprung (API und Worker müssen dieselben
Freigaben erhalten):

```yaml
services:
  api:
    environment:
      LUMEN_STORAGE_S3_ORIGINS: https://s3.example.org
  worker:
    environment:
      LUMEN_STORAGE_S3_ORIGINS: https://s3.example.org
```

Danach `./lumen start --directory /srv/lumen` verwenden. Datenträger zusätzlich
gezielt in API und Worker einbinden und mit `LUMEN_STORAGE_ROOTS` freigeben; der
vollständige Betreiberablauf steht in der Speicher-Dokumentation des Quellprojekts.
Der lokale Datenstamm muss auch ohne optionales Speicherziel verfügbar bleiben.

## Betrieb

`./lumen status`, `./lumen logs`, `./lumen stop` und `./lumen start` verwalten nur
diese Installation. `./lumen link` zeigt den privaten Einrichtungslink erneut.
Bei direktem Aufruf des Paket-Launchers den gewählten Datenordner jeweils mit
`--directory /srv/lumen` ergänzen. Der vom Einzeiler erzeugte Starter benötigt
diese Wiederholung nicht; sein Standardbefehl ist `status`.
Starten/Stoppen löscht keine Daten. Das Paket bietet absichtlich keinen pauschalen
Löschbefehl für Datenträger oder Docker-Volumes.

Für Sicherungen alle privaten Installationsschlüssel, App-Dateien, HTTPS-Daten und
einen konsistenten PostgreSQL-Export verschlüsselt sichern. Die Datenablage ist
kein Backup. Vor Updates eine getrennte Wiederherstellungsprobe verwenden.
Die älteren Host-Werkzeuge `deploy/recovery.py` und `deploy/update.py` bleiben
für Quellcodeinstallationen verfügbar. Sie sind **kein freigegebener direkter
Restore-/Updateweg für dieses Paket**. Ein vollständiger Paket-Restore und ein
Selbst-Updater sind noch offen; vor einem Versionswechsel einen passenden
Wiederherstellungsweg separat prüfen. Kein blindes Zurücksetzen eines
Images nach einer Datenbankmigration oder neuen Schreibzugriffen.
