# Lumen Server: Speicherklassen

Unter **Einstellungen → Verwaltung → Speicherziele** verwaltet die Serveradministration Speicherziele und fünf Klassen:

- **Nutzerdateien** (`data`): neue Files-Uploads, neue Dateiversionen und bewusst gespeicherte Kopien.
- **Photos** (`photos`): neue Fotooriginale und Vorschauen; eigener ausdrücklich
  zugewiesener Speicher, unabhängig vom logischen Drive-Bibliotheksordner.
- **Anwendungsdaten** (`app_data`): neue Gesprächskontextdateien, Notizanhänge und erzeugte Berichte/Audiodateien. Gedächtnis und Notiztexte bleiben in PostgreSQL.
- **Tresore** (`vault`): verschlüsselte KDBX-Fassungen; erst nach Einrichtung eines separaten geprüften Ziels aktiv.
- **Backups**: Restic-Repositories neu verbundener Geräte. Bereits verbundene Geräte behalten ihr Ziel, auch bei Wiederherstellung auf einem anderen Gerät.

Die PostgreSQL-Datenbank, Notiztexte und temporäre Verarbeitung bleiben lokal. Das ist kein Verschieben des gesamten Server-Datenverzeichnisses. Nutzer-/App-Dateien dürfen lokal bleiben. Neue Photos-Ziele, Tresore und Sicherungen benötigen ausdrücklich zusätzlichen Speicher; der bisherige lokale Restic-Dienst bleibt für Wiederherstellungen lesbar. Vorhandene Dateien werden mit `local-data`, vorhandene Geräte mit `local-backup` verknüpft. Ein neuer Standard verschiebt keine Daten. Auch ältere Versionen bleiben an ihrem ursprünglichen Ziel lesbar.

## Große Gerätesicherungen

Der native Client lädt Restic-Datenblöcke nacheinander hoch; Prüfungen und
Wiederherstellungen lesen weiterhin parallel. Der Server hält zusätzlich einen
separaten Uploadplatz für maximal 4 KiB große Restic-Sperrdateien frei, damit
lange Sicherungen ihre Sperre erneuern können. Beide Plätze sind begrenzt;
Authentifizierung, Speicherbudgets und Schutz vor Überschreiben gelten weiter.
Dieses Verhalten ist unabhängig vom gewählten S3-, Dateisystem- oder REST-Ziel.

## Festplatte, SMB oder NFS

Der Server startet unabhängig von externen Datenträgern. Datenbank, Anmeldung,
Einstellungen, Gesprächstexte und Engine-Arbeitsverzeichnis bleiben auf lokalem
Systemspeicher. Nur Zugriffe auf das fehlende Ziel werden abgewiesen.

1. Auf dem **lokalen Systemlaufwerk** einen dauerhaften, ausschließlich für Lumen
   verwendeten Stamm anlegen, zum Beispiel `/srv/lumen/storage` (root, Modus 0755).
   Diesen Stamm niemals selbst durch ein externes Laufwerk ersetzen.
2. Datenträger oder NAS als **Unter-Mounts** darunter einbinden, beispielsweise
   `/srv/lumen/storage/nas`. Auf dem Host optional konfigurieren: `nofail`, bei
   Netzwerkfreigaben zusätzlich `_netdev` und passende Timeouts. Keine
   `RequiresMountsFor`-/`WantsMountsFor`-Abhängigkeit von Docker auf diese Ziele.
   Keine Automounts verwenden, die schon beim Statuslesen einen Mount erzwingen.
3. Nur den stabilen lokalen Stamm in api und worker binden. `rslave` reicht
   spätere Mounts und Unmounts vom Host in laufende Container weiter. Voraussetzung:
   Linux-Docker-Host mit shared Mount-Propagation des Stamm-Dateisystems
   (`findmnt -T /srv/lumen/storage -o TARGET,PROPAGATION`). Docker Desktop unterstützt
   diese Propagation nicht; dort einen entsprechend eingerichteten Linux-Host nutzen.
   Beispiel für `compose.override.yaml` im Datenordner der Installation (bestehende
   Image-/Volume-Einträge erhalten). `./lumen` und der Update-Dienst laden sie;
   [Grenzen dabei](server-updates.md#eigene-composeoverrideyaml):

```yaml
services:
  api:
    volumes:
      - type: bind
        source: /srv/lumen/storage
        target: /storage
        bind:
          create_host_path: false
          propagation: rslave
  worker:
    volumes:
      - type: bind
        source: /srv/lumen/storage
        target: /storage
        bind:
          create_host_path: false
          propagation: rslave
```

4. **Auf dem tatsächlich eingebundenen Datenträger** einen dedizierten leeren
   Lumen-Ordner einrichten, z. B. `nas/lumen`. UID/GID 10001 benötigt Zugriff.
   Dort eine reguläre Datei `.lumen-storage` mit einer eindeutigen Kennung anlegen,
   etwa `example-nas-lumen-01`. Niemals im leeren lokalen Mountpunkt anlegen!
5. Das Ziel in `.env` freigeben (Dateiinhalt, kein Shell-Befehl):

```dotenv
LUMEN_STORAGE_ROOTS='{"nas":{"title":"Example NAS","path":"/storage/nas/lumen","marker":"example-nas-lumen-01"}}'
```

Eigene Zeilen in `.env` sind erlaubt. Die Zeilen, die Lumen erzeugt hat, weder
ändern noch ein zweites Mal setzen; `LUMEN_*_IMAGE` gehört nicht in `.env`.

Nach einmaligem Neuerstellen von api/worker steht das Verzeichnis zur Auswahl.
„Prüfen und hinzufügen“ überprüft Schreiben, Lesen, Überschreibschutz und Löschen
einer kleinen Testdatei. Es verwendet einen eigenen Unterordner pro Ziel. Die
Freigabe muss atomare Hardlinks und fsync unterstützen; andernfalls wird sie nicht
aktiviert. Symlinks als Speicherordner, Kennungsdatei oder Objekt sind gesperrt.

**Vorhandene direkte Mounts umstellen:** Bindings wie
`/mnt/nas/lumen:/storage/nas` verhindern den Containerstart, wenn das Quellverzeichnis
fehlt. Durch den stabilen Stamm ersetzen, statt Docker auf das externe Laufwerk
warten zu lassen. Bestehende Daten nicht verschieben: Ein optionaler Host-Bind-Mount
kann den bisherigen Lumen-Ordner unter dem neuen Stamm bereitstellen. Den bisherigen
Containerpfad, die Ziel-ID und den Marker beibehalten; dann ändern sich keine
Dateireferenzen. Bei anderen Containerpfaden nur die betreffende Freigabe in
`LUMEN_STORAGE_ROOTS` anpassen. Neue Konfiguration mit `docker compose config --quiet`
prüfen und nur api/worker neu erstellen; Images und Datenvolumes beibehalten.

Fehlt ein Unter-Mount oder dessen Kennungsdatei, zeigt die Speicherverwaltung
„Speicher nicht erreichbar“. Einstellungen bleiben bearbeitbar und Textgespräche
funktionieren. Kann die zusätzliche Berichtsdatei eines Gesprächs wegen eines
nicht erreichbaren oder vollen Ziels nicht gespeichert werden, bleibt die Antwort
in PostgreSQL erhalten; es wird keine Ersatzdatei lokal angelegt. Das Ereignis
`task.artifact_unavailable` hält dies fest. Datei-, Audio- und Routineaufträge
werden nicht als erfolgreich ausgegeben, wenn erforderliche Inhalte fehlen.

Sobald der Host das Ziel wieder einbindet, erkennt Lumen es beim nächsten Zugriff;
kein Neustart des Servers erforderlich. Netzwerk-Mounts können kernelbedingt hängen:
`nofail` schützt den Boot, ersetzt aber keine passenden I/O-Timeouts des NAS-Mounts.
Eine ausgefallene lokale Datenbank/Systemplatte fällt nicht unter diesen Schutz.

Technische Grundlage: [Docker Bind-Propagation](https://docs.docker.com/engine/storage/bind-mounts/).

## S3-kompatibel

Ein bestehender privater Bucket und ein auf diesen Bucket begrenzter Dienstzugang sind erforderlich. Es werden keine Buckets oder Cloud-Verträge angelegt.

Die erlaubten Dienstadressen werden auf dem Server in `.env` freigegeben:

```dotenv
LUMEN_STORAGE_S3_ORIGINS=https://s3.example.org,https://objectstore.example.org
```

Danach api/worker mit der neuen Containerkonfiguration erneut erstellen; ein
reiner Prozessneustart übernimmt keine geänderten Umgebungsvariablen. In Lumen **Speicherziel hinzufügen → S3-kompatibel** wählen, Name, Adresse, Bucket, optionales Präfix, Region und beide Schlüssel eingeben. HTTPS bleibt geprüft; ein ausdrücklich freigegebener HTTP-Endpunkt ist für ein vertrauenswürdiges internes Netz möglich. Pfadbasierte S3-Adressierung wird verwendet. Rechte: GetObject, PutObject und DeleteObject unter `<Präfix>/lumen/*`; ListBucket ist für den Lumen-Betrieb nicht erforderlich. Das Ziel muss bedingtes PutObject mit `If-None-Match: *` unterstützen. Der Verbindungstest lehnt einen Dienst ab, der vorhandene Inhalte überschreibt.

Zugangsschlüssel werden mit dem bestehenden Servergeheimnis verschlüsselt und nie über die Einstellungen zurückgeliefert. Sie lassen sich am Ziel über **Zugangsschlüssel erneuern** nach einer erneuten Prüfung ersetzen. Bucket, Präfix und Zielidentität bleiben unveränderlich, damit bestehende Dateien erreichbar bleiben. Für einen anderen Speicherort ein neues Ziel anlegen.

## Sicherungen, Kapazität und Wiederherstellung

Die externe Backup-Anbindung stellt das [Restic-REST-Protokoll](https://restic.readthedocs.io/en/stable/100_references.html#rest-backend) bereit. Der Desktop behält seine bisherigen Gerätezugangsdaten; S3-Schlüssel verlassen den Server nicht. Löschen bleibt auf Restic-Locks begrenzt, vorhandene Sicherungsblöcke können nicht überschrieben werden. `LUMEN_BACKUP_QUOTA_BYTES` gilt je Geräte-Repository, standardmäßig 100 GiB. Die Benutzer-Dateiquote `LUMEN_USER_QUOTA_BYTES` beträgt standardmäßig 10 GiB und zeigt keine physische Kapazität an. Ein größeres Ziel erhöht es nicht automatisch.

Direkte Datei-Uploads bleiben auf 64 MiB und Backup-Blöcke auf 128 MiB begrenzt. Größere Drive-Dateien verwenden den fortsetzbaren Upload in Abschnitten bis 4 MiB; dabei gelten weiterhin das logische Dateilimit sowie das gemeinsame Zwischen- und Zielspeicherbudget. S3-Lesevorgänge lesen bereichsweise: anfangs und nach einem Positionssprung 1 MiB, beim fortlaufenden Lesen 2 und dann 4 MiB. Der gehaltene Bereichscache ist auf 4 MiB pro Stream begrenzt; Transport- und Aufruferpuffer kommen hinzu. Das Objekt wird dafür nicht vollständig in temporären Speicher geladen. Die Speicherzuordnung selbst aktiviert keinen Hintergrund-Sync und keine
automatische Bestandsmigration. Der separat eingerichtete Drive-Abgleich
bleibt ein eigener [Vertrag](drive-sync.md).

**Für Disaster Recovery gehören PostgreSQL einschließlich Objektkatalog, LUMEN_SECRET_KEY und alle verwendeten Speicherziele zusammen.** Externe NAS-Ordner/Buckets müssen separat gesichert werden. Das bestehende `deploy/recovery.py` kopiert die lokalen Docker-Volumes, nicht automatisch externe Speicherziele. Bei einem Restore müssen dieselben Ziele, Marker und Freigaben wieder verfügbar sein. Externe Objektdateien sind kein eigenständig lesbarer Restic-Dateisystemordner; der Server stellt sie anhand des Datenbankkatalogs bereit.

## Prüfung

`tests/test_storage.py` prüft Klassenwechsel, Altbestände, native Importe, generierte Artefakte, Rechte, fehlende Freigaben, Quoten, Restic-Listen/Byte-Bereiche und Append-only. Mit `.runtime/restic` wird zusätzlich ein echter Init/Backup/Check/Restore-Durchlauf ausgeführt. Für einen disponiblen S3-Dienst:

```sh
env LUMEN_TEST_S3_URL=http://127.0.0.1:PORT .venv/bin/pytest -q tests/test_storage.py
```

Optional `LUMEN_TEST_S3_KEY` und `LUMEN_TEST_S3_SECRET` setzen. Der Test erstellt ausschließlich neue `lumen-test-…`-Buckets; deshalb niemals gegen einen produktiven Bucket betreiben. Ohne S3-Testadresse werden diese beiden Fälle ausdrücklich übersprungen. Lokal wurden sie mit Moto 5.2.3 als S3-Emulator geprüft; das ersetzt keine Prüfung eines konkreten NAS-/S3-Anbieters.

## Sichtbarkeit und Belegung

Speicherzweck und physisches Ziel sind unabhängig. `files.purpose` unterscheidet `user`, `context`, `note_asset` und `task_result`. Nur `user` wird in Files, dessen Papierkorb/Ordnerzähler und als Datei in der globalen Suche aufgeführt. Reader, bestehende Kontextverknüpfungen und appbezogene Downloads bleiben über ihre berechtigten Verweise erreichbar. Die Einstufung gewährt niemals zusätzliche Zugriffsrechte auf fremde Daten oder Projekte. Persönliche Anwendungsdaten werden kein gemeinsamer Systembestand.

`POST /api/files/{id}/save` erzeugt eine eigenständige Nutzerkopie im Datenziel und hält ihre Herkunft mit `saved_from` fest. Wiederholte Klicks liefern dieselbe Kopie, auch wenn sie bereits umbenannt oder in den Papierkorb verschoben wurde. App-Dateien können nicht über Files umbenannt, favorisiert, verschoben oder wiederhergestellt werden. Der Export einer Erinnerung erfolgt in Lumen Wissen unter **Mehr → Als Markdown exportieren**, ohne eine interne Datei in Files anzulegen.

Migration 057 ordnet unveränderte, unorganisierte Dateien mit tatsächlichem `tasks.artifact_id`-Verweis als Auftragsergebnisse ein. Notizanhänge werden nur anhand ihrer belegten Notizreferenz, Prüfsumme und deterministischen UUID erkannt. Bereits organisierte/umbenannte/favorisierte Dateien und unklare Altbestände bleiben Nutzerdateien. Insbesondere werden alte Kontextdateien nicht anhand ihres Namens geraten. Es werden weder Inhalte verschoben noch gelöscht.

Unter Einstellungen wird die für das angemeldete Konto sichtbare Belegung getrennt angezeigt: Nutzerdateien mit allen Versionen/Papierkorb; App-Dateien plus gespeicherte Wissenstexte (ohne Datenbank-Metadaten); eigene externe Backup-Blöcke. Freigaben auf einzelne Daten bleiben maßgeblich. Der Engine-Cache wird in dieser kontoweiten Ansicht nicht ermittelt (`cache=null`); die kontoweite Belegungsantwort liefert `limit=0`, während die getrennten Schreibquoten wirksam bleiben. Lokale Restic-Volumes sind im API-Container nicht messbar und werden ausdrücklich als unvollständig erfasst ausgewiesen. Anonyme Upload-/S3-Lesepuffer werden beim Schließen automatisch entfernt; bestehende Engine-Caches werden nicht während laufender Engines gelöscht. Die Benutzer-Dateiquote gilt gemeinsam für Nutzer- und App-Dateiblobs einschließlich aller Versionen und Papierkorbeinträge, nicht zusätzlich für PostgreSQL-Texte. Die Prüfung bleibt an den jeweiligen internen Zielbestand gebunden; vorhandene Altbestände werden nicht zusammengeführt. Bei freigegebenen Ordnern zählt die vollständige Belegung des Zielbestands.

Rollback: Erst api/worker stoppen und zur letzten Version mit Storage-Unterstützung zurückkehren. Migration 057 ist additiv; ein alter Server kann die weiterhin vorhandenen Inhalte lesen, würde App-Dateien aber wieder in Files anzeigen. Die ursprüngliche Herkunft und die neuen Nutzerkopien sollten nicht durch Löschen der Spalten verloren gehen.

### Historischer installierter Nachweis: Datentrennung (2026-10-06)

Version `6b9f60a`: 169 Tests bestanden, 6 optionale Tests übersprungen; NAS-/S3- und Restic-Roundtrips ausgeführt. API-/Worker-Dateihashes stimmen mit dem isoliert gebauten Kandidaten überein. Die vier vorhandenen Ergebnisdateien behielten ID, Prüfsumme, Größe und Speicherziel. Im authentifizierten Browser waren sie aus Files entfernt und bei ihren Aufträgen weiter lesbar; „In Files speichern“ erzeugte eine eigene, lesbare Nutzerkopie. Speicherbelegung und die drei Speicherklassen wurden in der installierten Oberfläche geprüft. Datenbank und bisherige Images wurden vor dem Update gesichert.


## Speicherpflicht und Verschlüsselung (Migration 061)

**Vault → Speicher einrichten** führt durch Auswahl, Prüfung und Aktivierung eines
zusätzlichen Volumes, NAS oder S3-Ziels. Ein zweiter Ordner auf derselben
Dateisystempartition wie `LUMEN_DATA` wird für Tresore und Sicherungen abgelehnt.
Nicht initialisierte Geräterepositories können beim nächsten Restic-Init auf das
neue Standardziel wechseln, nachdem das bisherige Ziel sicher mit 404 bestätigt
wurde. Bereits vorhandene lokale Repositories bleiben lesbar; ihr Umzug ist nicht
automatisch implementiert.

Zusätzliche Dateiverschlüsselung ist pro Speicherziel **Opt-in und standardmäßig aus**.
Unter **Einstellungen → Verwaltung → Speicherziele → Zusätzliche Dateiverschlüsselung** aktivieren.
Danach werden neue Dateiblobs serverseitig mit AES-256-GCM verschlüsselt. Pro Objekt wird
ein HKDF-Schlüssel aus `LUMEN_SECRET_KEY` und zufälligem Salt abgeleitet. 64-KiB-
Datensätze binden Objektidentität, Reihenfolge und Gesamtlänge authentifiziert ein.
S3 verwendet den oben beschriebenen Bereichscache bis 4 MiB pro Stream. Tresore bleiben zusätzlich KDBX-
verschlüsselt; Restic behält seine eigene Verschlüsselung. Die äußere Verschlüsselung
ist keine Ende-zu-Ende-Verschlüsselung normaler Files-Inhalte. PostgreSQL-Notiztexte,
Metadaten und aktive Engine-Caches sind nicht durch diese Objektschicht verschlüsselt.
Dafür ist verschlüsselter Host-/VM-Speicher erforderlich.

Ausschalten gilt nur für neue Dateien; bereits verschlüsselte Objekte bleiben
verschlüsselt und lesbar. Die gespeicherte Objektkennung bestimmt auch bei
unterbrochenen Uploads das ursprüngliche Format, unabhängig vom aktuellen Schalter.

**Einstellungen → Verwaltung → Speicherziele → Bestehende Dateien verschlüsseln** übernimmt bewusst alte
Dateien. **Vault → Vorhandene Tresore übertragen** verschiebt bisherige Datenbank-
KDBX-Fassungen. Jede Übernahme kopiert, liest zurück und vergleicht SHA-256, bevor
die Datenbankreferenz atomar wechselt. Unterbrochene Übernahmen sind wiederholbar.
Alte Files-Objekte werden erst nach erfolgreichem Wechsel zur Löschung vorgemerkt;
Datenbank-Vaultbytes werden in derselben Transaktion entfernt. Alte Datenbankseiten
können bis zur PostgreSQL-Bereinigung weiterhin Platz belegen.

Pro Ziel: 100 GiB Budget und max(10 GiB, 10 %) freie Reserve als Vorgabe, im UI
anpassbar. Warnung ab 80 % Budget; bei Erreichen der Grenzen Schreibpause. Bereits
lesbare Daten bleiben erreichbar. S3 bietet nur Budgetkontrolle, keine zugesicherte
physische Freiplatzmessung. Ausfallende Ziele erhalten niemals einen lokalen Ersatz.
Persistierte Uploadreservierungen zählen zum Budget, auch nach einem Absturz; eine
Wiederholung desselben Objekts ist sicher. Unbekannte Restobjekte werden nicht
auf Verdacht gelöscht.

Neue gewöhnliche Datei-Uploads erhalten vor dem Objektschreiben einen dauerhaften
Bereinigungsmarker. Der schreibende Vorgang hält dessen Zeilensperre bis zur
Veröffentlichung; Metadaten und Entfernen des Markers werden gemeinsam bestätigt.
Ein Schreib-/Metadatenfehler lässt den Marker zurück, auch wenn noch kein Blob
existiert. Die Bereinigung entfernt dann Objekt und Budgetreservierung, niemals
eine bereits veröffentlichte Datei. Hash-/Verschlüsselungsreservierungen bleiben
bis zur tatsächlichen Bereinigung erhalten. Ältere unzugeordnete Reservierungen
werden weiterhin nicht anhand ihres Alters oder Dateinamens gelöscht.

### Fortsetzbare Drive-Übertragungen: gemeinsamer Zwischenspeicher

Noch nicht abgeschlossene Uploads liegen dauerhaft unter
`LUMEN_DATA/drive-uploads`. Das ist ein expliziter Übertragungszwischenspeicher,
auch wenn das endgültige Dateiziel extern liegt; es gibt keinen lokalen Ersatz
für ein ausgefallenes Ziel. Die Aufnahme reserviert die gesamte Dateigröße über
alle Konten/Geräte hinweg. Vor jedem Abschnitt werden Budget und verbleibende
Reservierungen erneut gegen den freien Platz auf **diesem tatsächlichen
Dateisystem** geprüft. Die Aufnahme und Schreibvorgänge sind pro Server/Dateisystem
serialisiert. Unabhängige Fremdprogramme können weiterhin freien Platz verbrauchen.

- `LUMEN_DRIVE_STAGE_BUDGET_BYTES`: gemeinsam höchstens 10 GiB aktive Übertragungen.
- `LUMEN_DRIVE_STAGE_RESERVE_BYTES`: mindestens 10 GiB frei lassen.
- `LUMEN_DRIVE_STAGE_RESERVE_PERCENT`: mindestens 10 Prozent der tatsächlichen
  Dateisystemkapazität frei lassen; es gilt die größere der beiden Reserven.

Diese Deploymentwerte sind ausdrücklich an die Größe des Datenvolumes anzupassen;
auf kleinen dedizierten PVCs blockiert die Vorgabe sonst neue Übertragungen.
Die Reserve schützt auch Datenbank/Engine/Logs, sofern sie dasselbe Dateisystem
nutzen. Sie ist unabhängig vom freien Platz des externen Ziels und von dessen
Budget. Bei zu wenig Platz bleibt der bestätigte Offset unverändert (507);
Status, Abbrechen und bereits lesbare Dateien bleiben erreichbar. Fortsetzen ist
nach Freigabe von Platz möglich, Abbrechen/Abschluss geben die Reservierung frei.
Bestehende angefangene Uploads werden wegen neuer Grenzen nicht gelöscht. Ein
Absturz nach Dateischreiben vor der Offsetbestätigung kann kurzfristig konservativ
mehr Platz reservieren; keine Daten werden dafür verworfen.

Ein gepufferter HTTP-Upload gleichzeitig (weitere erhalten 503), max. 180 Sekunden.
Docker-Logs: 3 × 10 MB pro Dienst. Speicherobergrenzen API 1 GiB und Worker 4 GiB sind
über `LUMEN_API_MEMORY`/`LUMEN_WORKER_MEMORY` anpassbar; dies sind Limits, kein
reservierter RAM und keine Zusage, dass lokale Sprachmodelle in eine kleine VM passen.

**Aufträge zugleich:** Compose und das Helm-Chart führen drei Aufträge zugleich aus
(`LUMEN_JOB_CONCURRENCY`, im Chart `jobConcurrency`; 1–16, ohne jede Vorgabe einen).
Sind alle Plätze belegt, kommt zuerst, was eine Person selbst begonnen oder von Hand
gestartet hat, samt seinen Teilaufträgen, danach, was Lumen von sich aus beginnt
(Routinen, Wecken, Lernen), je nach Eingang. Solange Personen ständig fragen, wartet
Lumens eigene Arbeit. Aufträge
desselben Gesprächs laufen weiter nacheinander, Spracherkennung und Sprachausgabe je
einzeln. Freistellen, Hochskalieren und Wiederherstellen laufen auf dem ganzen Server einzeln:
Ein Freistellen belegt rund 2 GiB, zwei zugleich passen nicht in die 4 GiB des Workers. Der
nächste Auftrag wartet in der Warteschlange und belegt dabei keinen Platz. Maske, Drehen,
Ausschnitt und Farbe laden kein Modell und warten nicht darauf. Ein Diktat läuft in der API und
kann neben der Spracherkennung eines Auftrags rechnen. Eine Projektausgabe mit Ton (Audio, Podcast, Wortwechsel, Video) zählt von Anfang
an als Sprachausgabe: Sie wartet in der Warteschlange und belegt dabei keinen Platz.
Das Lernen nach einer Antwort ist ein eigener Auftrag: Er kommt nach den vor ihm
eingereihten an die Reihe, sobald ein Platz frei ist, gibt den Platz vor dem Lernen zurück,
und die Lernläufe einer Person folgen nacheinander. Er bindet aber einen Abholer: Unter vier
Plätzen gibt es dafür einen zusätzlichen, sodass eine Frage erst bei Lernläufen mehrerer
Personen zugleich warten muss; ab vier gibt es keinen zusätzlichen. Neue Aufträge nimmt
der Worker auf die Datenbankmeldung hin sofort auf; bleibt sie aus, greift der Takt von
zwei Sekunden. Gemessen mit drei Aufträgen zugleich und einem Modell-Ersatz: Spitze
2,1 GiB im Worker (mit vier 2,5 GiB), rund 0,5 GiB je laufender Engine; Engines laufen
höchstens so viele wie Plätze, mindestens vier sind möglich. Acht Plätze brauchen etwa
4,5 GiB (gerechnet, nicht gemessen), also ein höheres `LUMEN_WORKER_MEMORY` als die
voreingestellten 4 GiB. Jeder Platz hält außerdem zwei der 100 Datenbankverbindungen
offen. Mit 2 GiB beendet der Kernel Engines und Aufträge scheitern; wer das Limit klein hält, setzt
`LUMEN_JOB_CONCURRENCY=1`. Bildanalyse, Bildbearbeitung, Spracherkennung und Sprachausgabe brauchen
ihren Speicher zusätzlich.

**Wiederherstellung:** Datenbankkatalog, unverändertes `LUMEN_SECRET_KEY` und alle
Objektziele zusammen erhalten. Das vorhandene Server-Recoverypaket enthält lokale
Volumes und Schlüssel, aber keine Kopie externer Buckets/NAS. Externe Ziele separat
sichern und vor Wiederinbetriebnahme identisch einbinden. Schlüsselwechsel ohne
Neuverschlüsselung ist nicht unterstützt. Nach Migration/verschlüsselten Writes
kein Rollback auf Server vor 061: entweder eine storage-kompatible Fassung verwenden
oder einen vollständigen konsistenten Stand vor der Umstellung wiederherstellen.

## Übersicht und Lumen-Einrichtung (12.10.2026)

Einstellungen → Verwaltung → Speicherziele zeigt Zielkarten mit Zustand, Lumen-Belegung,
Budget und Verwendung. Physischer freier Speicher, Limits, Verschlüsselung,
Schlüsselwechsel und Verbindungsprüfung liegen unter „Details und Einstellungen“.
Zuordnung und bestehende Migration bleiben separat zugänglich; Änderungen an
Standards verschieben keine Daten und ändern keine gepinnten Gerätebackups.

„Speicher hinzufügen“ führt durch Speicherart, Verbindung, Verwendung und Prüfung.
Ein Fehler nach erfolgreicher Zielanlage lässt deren ID erhalten; Wiederholung
setzt Limits/Zuordnungen fort, ohne erneut ein Ziel anzulegen. Bei fehlender
Serverantwort nach Anlage erst die Übersicht neu laden, um einen unklaren Ausgang
nicht durch blindes Wiederholen zu duplizieren.

Bei der Einrichtung wählt der Administrator einen freigegebenen Ordner oder einen
freigegebenen S3-Endpunkt und trägt die Verbindungsdaten selbst ein. Erst
„Prüfen und hinzufügen“ legt das Ziel an.

Abnahme: `tests/test_rust_storage_admin.py` und `scripts/check_storage_browser.cjs`.
