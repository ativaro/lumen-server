# Lumen Server: Speicherklassen

Unter **Einstellungen → Speicher** verwaltet die Serveradministration Speicherziele und vier Klassen:

- **Nutzerdateien** (`data`): neue Files-Uploads, neue Dateiversionen und bewusst gespeicherte Kopien.
- **Anwendungsdaten** (`app_data`): neue Gesprächskontextdateien, Notizanhänge und erzeugte Berichte/Audiodateien. Gedächtnis und Notiztexte bleiben in PostgreSQL.
- **Tresore** (`vault`): verschlüsselte KDBX-Fassungen; erst nach Einrichtung eines separaten geprüften Ziels aktiv.
- **Backups**: Restic-Repositories neu verbundener Geräte. Bereits verbundene Geräte behalten ihr Ziel, auch bei Wiederherstellung auf einem anderen Gerät.

Die PostgreSQL-Datenbank, Notiztexte und temporäre Verarbeitung bleiben lokal. Das ist kein Verschieben des gesamten Server-Datenverzeichnisses. Nutzer-/App-Dateien dürfen lokal bleiben. Neue Tresore und Sicherungen benötigen ausdrücklich zusätzlichen Speicher; der bisherige lokale Restic-Dienst bleibt für Wiederherstellungen lesbar. Vorhandene Dateien werden mit `local-data`, vorhandene Geräte mit `local-backup` verknüpft. Ein neuer Standard verschiebt keine Daten. Auch ältere Versionen bleiben an ihrem ursprünglichen Ziel lesbar.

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
   Beispiel für `compose.override.yaml` (bestehende Image-/Volume-Einträge erhalten):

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
LUMEN_STORAGE_S3_ORIGINS=https://s3.example.org,https://minio.example.org
```

Danach api/worker neu starten. In Lumen **Speicherziel hinzufügen → S3-kompatibel** wählen, Name, Adresse, Bucket, optionales Präfix, Region und beide Schlüssel eingeben. HTTPS bleibt geprüft; ein ausdrücklich freigegebener HTTP-Endpunkt ist für ein vertrauenswürdiges internes Netz möglich. Pfadbasierte S3-Adressierung wird verwendet. Rechte: GetObject, PutObject und DeleteObject unter `<Präfix>/lumen/*`; ListBucket ist für den Lumen-Betrieb nicht erforderlich. Das Ziel muss bedingtes PutObject mit `If-None-Match: *` unterstützen. Der Verbindungstest lehnt einen Dienst ab, der vorhandene Inhalte überschreibt.

Zugangsschlüssel werden mit dem bestehenden Servergeheimnis verschlüsselt und nie über die Einstellungen zurückgeliefert. Sie lassen sich am Ziel über **Zugangsschlüssel erneuern** nach einer erneuten Prüfung ersetzen. Bucket, Präfix und Zielidentität bleiben unveränderlich, damit bestehende Dateien erreichbar bleiben. Für einen anderen Speicherort ein neues Ziel anlegen.

## Sicherungen, Kapazität und Wiederherstellung

Die externe Backup-Anbindung stellt das [Restic-REST-Protokoll](https://restic.readthedocs.io/en/stable/100_references.html#rest-backend) bereit. Der Desktop behält seine bisherigen Gerätezugangsdaten; S3-Schlüssel verlassen den Server nicht. Löschen bleibt auf Restic-Locks begrenzt, vorhandene Sicherungsblöcke können nicht überschrieben werden. `LUMEN_BACKUP_QUOTA_BYTES` gilt je Geräte-Repository, standardmäßig 100 GiB. Das Files-Arbeitsraumlimit bleibt `LUMEN_WORKSPACE_QUOTA_BYTES` (10 GiB); dies ist ein logisches Limit, keine Anzeige der physischen Kapazität. Ein größeres Ziel erhöht es nicht automatisch.

Drive-Uploads haben im neuen Transferkandidaten keine feste 64-MiB-Dateigrenze mehr. Speicherbudget, Arbeitsraumquota und freier Staging-/Temporärplatz bleiben verbindlich. Backup-Blöcke bleiben auf 128 MiB begrenzt. S3-Lesevorgänge verwenden begrenzte Range-Puffer; größere Uploads werden in S3-Multipart-Teile aufgeteilt. Drive benötigt lokalen Staging-Platz in Dateigröße. Kein Hintergrund-Sync und keine automatische Bestandsmigration.

**Für Disaster Recovery gehören PostgreSQL einschließlich Objektkatalog, LUMEN_SECRET_KEY und alle verwendeten Speicherziele zusammen.** Externe NAS-Ordner/Buckets müssen separat gesichert werden. Das bestehende `deploy/recovery.py` kopiert die lokalen Docker-Volumes, nicht automatisch externe Speicherziele. Bei einem Restore müssen dieselben Ziele, Marker und Freigaben wieder verfügbar sein. Externe Objektdateien sind kein eigenständig lesbarer Restic-Dateisystemordner; der Server stellt sie anhand des Datenbankkatalogs bereit.

## Prüfung

`tests/test_storage.py` prüft Klassenwechsel, Altbestände, native Importe, generierte Artefakte, Rechte, fehlende Freigaben, Quoten, Restic-Listen/Byte-Bereiche und Append-only. Mit `.runtime/restic` wird zusätzlich ein echter Init/Backup/Check/Restore-Durchlauf ausgeführt. Für einen disponiblen S3-Dienst:

```sh
env LUMEN_TEST_S3_URL=http://127.0.0.1:PORT .venv/bin/pytest -q tests/test_storage.py
```

Optional `LUMEN_TEST_S3_KEY` und `LUMEN_TEST_S3_SECRET` setzen. Der Test erstellt ausschließlich neue `lumen-test-…`-Buckets; deshalb niemals gegen einen produktiven Bucket betreiben. Ohne S3-Testadresse werden diese beiden Fälle ausdrücklich übersprungen. Lokal wurden sie mit Moto 5.2.3 als S3-Emulator geprüft; das ersetzt keine Prüfung eines konkreten NAS-/S3-Anbieters.

## Sichtbarkeit und Belegung

Speicherzweck und physisches Ziel sind unabhängig. `files.purpose` unterscheidet `user`, `context`, `note_asset` und `task_result`. Nur `user` wird in Files, dessen Papierkorb/Ordnerzähler und als Datei in der globalen Suche aufgeführt. Reader, bestehende Kontextverknüpfungen und appbezogene Downloads bleiben über ihre berechtigten Verweise erreichbar. Die Einstufung gewährt niemals zusätzliche Arbeitsraumrechte. Persönliche Anwendungsdaten werden kein gemeinsamer Systembestand.

`POST /api/files/{id}/save` erzeugt eine eigenständige Nutzerkopie im Datenziel und hält ihre Herkunft mit `saved_from` fest. Wiederholte Klicks liefern dieselbe Kopie, auch wenn sie bereits umbenannt oder in den Papierkorb verschoben wurde. App-Dateien können nicht über Files umbenannt, favorisiert, verschoben oder wiederhergestellt werden. Der Export einer Erinnerung erfolgt in Lumen Wissen unter **Mehr → Als Markdown exportieren**, ohne eine interne Datei in Files anzulegen.

Migration 057 ordnet unveränderte, unorganisierte Dateien mit tatsächlichem `tasks.artifact_id`-Verweis als Auftragsergebnisse ein. Notizanhänge werden nur anhand ihrer belegten Notizreferenz, Prüfsumme und deterministischen UUID erkannt. Bereits organisierte/umbenannte/favorisierte Dateien und unklare Altbestände bleiben Nutzerdateien. Insbesondere werden alte Kontextdateien nicht anhand ihres Namens geraten. Es werden weder Inhalte verschoben noch gelöscht.

Unter Einstellungen wird die Belegung getrennt angezeigt: Nutzerdateien mit allen Versionen/Papierkorb; App-Dateien plus gespeicherte Wissenstexte (ohne Datenbank-Metadaten); eigener Engine-Cache im gewählten Arbeitsraum; eigene externe Backup-Blöcke. Lokale Restic-Volumes sind im API-Container nicht messbar und werden ausdrücklich als unvollständig erfasst ausgewiesen. Die Cache-Ermittlung folgt keinen Symlinks und bricht oberhalb von 10.000 Einträgen mit „Nicht ermittelbar“ ab. Anonyme Upload-/S3-Lesepuffer werden beim Schließen automatisch entfernt; bestehende Engine-Caches werden nicht während laufender Engines gelöscht. Das Arbeitsraumlimit gilt weiterhin gemeinsam für Nutzer- und App-Dateiblobs, nicht zusätzlich für PostgreSQL-Texte.

Rollback: Erst api/worker stoppen und zur letzten Version mit Storage-Unterstützung zurückkehren. Migration 057 ist additiv; ein alter Server kann die weiterhin vorhandenen Inhalte lesen, würde App-Dateien aber wieder in Files anzeigen. Die ursprüngliche Herkunft und die neuen Nutzerkopien sollten nicht durch Löschen der Spalten verloren gehen.

### Installierter Nachweis: Datentrennung (2026-10-06)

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
Unter **Einstellungen → Speicher → Zusätzliche Dateiverschlüsselung** aktivieren.
Danach werden neue Dateiblobs serverseitig mit AES-256-GCM verschlüsselt. Pro Objekt wird
ein HKDF-Schlüssel aus `LUMEN_SECRET_KEY` und zufälligem Salt abgeleitet. 64-KiB-
Datensätze binden Objektidentität, Reihenfolge und Gesamtlänge authentifiziert ein.
S3 liest Bereiche mit höchstens 1 MiB Cache. Tresore bleiben zusätzlich KDBX-
verschlüsselt; Restic behält seine eigene Verschlüsselung. Die äußere Verschlüsselung
ist keine Ende-zu-Ende-Verschlüsselung normaler Files-Inhalte. PostgreSQL-Notiztexte,
Metadaten und aktive Engine-Caches sind nicht durch diese Objektschicht verschlüsselt.
Dafür ist verschlüsselter Host-/VM-Speicher erforderlich.

Ausschalten gilt nur für neue Dateien; bereits verschlüsselte Objekte bleiben
verschlüsselt und lesbar. Die gespeicherte Objektkennung bestimmt auch bei
unterbrochenen Uploads das ursprüngliche Format, unabhängig vom aktuellen Schalter.

**Einstellungen → Speicher → Bestehende Dateien verschlüsseln** übernimmt bewusst alte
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

Ein gepufferter HTTP-Upload gleichzeitig (weitere erhalten 503), max. 180 Sekunden,
ein Hintergrundauftrag als Vorgabe (`LUMEN_JOB_CONCURRENCY`, 1–4). Docker-Logs:
3 × 10 MB pro Dienst. Speicherobergrenzen API 1 GiB und Worker 2 GiB sind über
`LUMEN_API_MEMORY`/`LUMEN_WORKER_MEMORY` anpassbar; dies sind Limits, kein reservierter
RAM und keine Zusage, dass lokale Sprachmodelle in eine kleine VM passen.

**Wiederherstellung:** Datenbankkatalog, unverändertes `LUMEN_SECRET_KEY` und alle
Objektziele zusammen erhalten. Das vorhandene Server-Recoverypaket enthält lokale
Volumes und Schlüssel, aber keine Kopie externer Buckets/NAS. Externe Ziele separat
sichern und vor Wiederinbetriebnahme identisch einbinden. Schlüsselwechsel ohne
Neuverschlüsselung ist nicht unterstützt. Nach Migration/verschlüsselten Writes
kein Rollback auf Server vor 061: entweder eine storage-kompatible Fassung verwenden
oder einen vollständigen konsistenten Stand vor der Umstellung wiederherstellen.

## Übersicht und Lumen-Einrichtung (12.10.2026)

Einstellungen → Server → Speicher zeigt Zielkarten mit Zustand, Lumen-Belegung,
Budget und Verwendung. Physischer freier Speicher, Limits, Verschlüsselung,
Schlüsselwechsel und Verbindungsprüfung liegen unter „Details und Einstellungen“.
Zuordnung und bestehende Migration bleiben separat zugänglich; Änderungen an
Standards verschieben keine Daten und ändern keine gepinnten Gerätebackups.

„Speicher hinzufügen“ führt durch Speicherart, Verbindung, Verwendung und Prüfung.
Ein Fehler nach erfolgreicher Zielanlage lässt deren ID erhalten; Wiederholung
setzt Limits/Zuordnungen fort, ohne erneut ein Ziel anzulegen. Bei fehlender
Serverantwort nach Anlage erst die Übersicht neu laden, um einen unklaren Ausgang
nicht durch blindes Wiederholen zu duplizieren.

„Mit Lumen sprechen“ nutzt den persönlichen Modellanbieter und die Persona des
Administrators. Der Assistent erhält Nachrichten sowie von ihm abgefragte,
freigegebene Speichermetadaten, keine Wizard-Schlüssel oder Inhalte. Er kann
`catalogue` und `inspect_root` ausführen. Letzteres liest Root/Marker ohne Dateien
oder Unterverzeichnisse anzulegen; die eigentliche Schreibprüfung erfolgt beim
Abschluss des Wizards. Ein `dedicated`-Ergebnis bezeichnet eine andere
Dateisystempartition, nicht lediglich einen eigenen Ordner.

Gespräche sind keine normalen Aufträge/Chats: kurzlebiger verschlüsselter,
authentifizierter, nutzergebundener Fortsetzungskontext (30 Minuten), private
Engine-Sitzungen werden nach jedem Entscheidungsschritt gelöscht. Sitzung und
Adminrolle werden während des Laufs wiederholt geprüft. Höchstens vier
Modellentscheidungen pro Nachricht, zwei gleichzeitige Einrichtungsläufe je
API-Prozess. Vorschläge werden serverseitig gegen aktuelle Freigaben validiert und
füllen erst nach „In den Wizard übernehmen“ die Felder. Der Assistent kann weder
mounten noch formatieren, Netzwerkbereiche scannen oder Einstellungen ändern.
Unbekannte NAS-Geräte werden durch Rückfragen/Anleitung erschlossen. Fehlender
Provider blockiert nur die Hilfe, die manuelle Einrichtung bleibt verfügbar.

Abnahme: `tests/test_storage_assistant.py`, `tests/test_engine_contract.py`,
`scripts/check_storage_browser.cjs`; reale Modellprüfung separat im Releasebeleg.


Installiert auf Talos Staging und Produktion am 12.10.2026. Echter Modellpfad
und installierte HTTPS-Browseroberfläche bestanden; bestehende Ziele und
Zuordnungen unverändert. Belege, Image-Identitäten und Rückweg:
[tasks/storage-assistant.md](../tasks/storage-assistant.md).

## Bestehende Speicher bearbeiten

Auf jeder beschreibbaren Speicherkarte öffnet **Bearbeiten** einen gemeinsamen
Dialog für Name, Budget, freie Reserve bei Laufwerken, zusätzliche Verschlüsselung
und optionalen S3-Schlüsselwechsel. Der Server speichert die Einstellungen atomar;
neue Schlüssel müssen zuerst die vorhandene Lese-/Schreibprüfung bestehen. Ohne
Schlüsselwechsel bleiben verschlüsselte Zugangsdaten unangetastet. Die aktuellen
Schlüssel werden niemals an den Browser zurückgegeben. Auch offline können Name
und Grenzen bearbeitet werden, solange kein Schlüsselwechsel verlangt wird.

Adresse, Bucket, Region, Präfix und Laufwerk werden zur Orientierung angezeigt.
Der tatsächliche Ablageort bleibt unveränderlich, weil bestehende Dateien und
Backups daran gebunden sind. Für einen anderen Ablageort ein neues Ziel einrichten;
eine Umbenennung oder geänderte Standardzuordnung verschiebt keine Bestandsdaten.
Historische REST-Ziele bleiben nur für Wiederherstellung verfügbar.

API (nur Serveradministration): `GET /api/storage/targets/{id}` liefert ausschließlich
freigegebene Verbindungsmetadaten. `PUT /api/storage/targets/{id}` übernimmt Name,
Grenzen, Verschlüsselungswahl und optional `credentials` gemeinsam. Zusätzliche
Felder (insbesondere Zielpfade/Adressen) werden abgewiesen. Bestehende einzelne
Limits-/Encryption-/Credentials-Endpunkte bleiben für bisherige Aufrufer erhalten.
Prüfung: `tests/test_storage_edit.py`, bestehende Safety-/Offline-Tests; Browserweg
mit lokalen Testdaten inklusive Speichern, Abbrechen, DE/EN und 320–1440 px.
