# Lumen Server · Containerpaket

Dieses Paket startet eine vollständige Lumen-Installation aus festen geprüften
Container-Images. Es enthält keinen Quellcode-Build. Benötigt werden ein lokaler
Linux-x86_64-Docker-Host mit Docker Compose und eine POSIX-Shell. Dieses erste
Paket unterstützt reguläre UID-Zuordnungen; Rootless Docker und ARM sind nicht
qualifiziert. Die KI-Sandbox benötigt einen passenden Linux-Kernel (Landlock ABI6+),
die gebündelte Bedeutungssuche AVX2. Fehlende Fähigkeiten nicht durch privilegierte
Container umgehen. Docker-Socket und Hoststeuerung sind nicht in der Web-App.

Das vollständige API-Image belegt entpackt rund 5,7 GiB, einschließlich der
vorhandenen Medien- und KI-Laufzeiten. Zusätzlichen Platz für Docker, Updates und
eigene Daten einplanen. Die gemeinsame Bedeutungssuche ist bereits enthalten und
bleibt nach dem Start im Speicher; Datenbank und Auftragsdienst kommen hinzu.

## Start

Archiv aus einem vertrauenswürdigen Kanal beziehen und dessen SHA-256 separat
prüfen. Bei privaten Images vorab `docker login REGISTRY` mit dem eigenen Zugang.
Dann entpacken, in den Ordner `lumen-server` wechseln und `./lumen` starten.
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
Bei abweichendem Datenordner jeweils `--directory /srv/lumen` ergänzen.
Starten/Stoppen löscht keine Daten. Das Paket bietet absichtlich keinen pauschalen
Löschbefehl für Datenträger oder Docker-Volumes.

Für Sicherungen alle privaten Installationsschlüssel, App-Dateien, HTTPS-Daten und
einen konsistenten PostgreSQL-Export verschlüsselt sichern. Die Datenablage ist
kein Backup. Vor Updates eine getrennte Wiederherstellungsprobe verwenden.
Die vorhandenen geprüften Host-Werkzeuge für Recovery/Update bleiben verfügbar;
dieses erste Containerpaket ersetzt deren administrativen Wiederherstellungsablauf
noch nicht durch einen neuen Selbst-Updater. Kein blindes Zurücksetzen eines
Images nach einer Datenbankmigration oder neuen Schreibzugriffen.
