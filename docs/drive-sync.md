# Lumen Drive und Desktopabgleich

Stand 7. Oktober 2026. Die Server-Dateiapp heißt Lumen Drive; der native Dateimanager
bleibt Lumen Files. Bestehende Dateirouten und IDs bleiben unverändert. Der Ausbau
steht in `tasks/plan.md` §11 und `tasks/todo.md` S-00–S-14. Nicht abgehakte Pakete
sind noch nicht ausgeliefert.

## Geprüfte Quellen (S-00)

Die aktuelle installierbare Desktop-Quelle ist `../lumen-search-qml` (Git-Remote
ativaro/lumen, geprüfter Ausgangsstand 1a4085b). `install.sh` übernimmt
`files/*.py`, Styles, Übersetzungen und QML. `lumen-distribution` enthält ältere
Module und ist nicht die Quelle für diesen Ausbau. `wissen_sync.py`,
`wissen_data.py`, `projects_data.py`, `lumen_connect.py`, `lumen_connect_gui.py`
stimmen SHA-256-genau mit `~/.local/share/lumen/files` überein.

Projektzuordnung: native Library `workbench/records` enthält Projekte; native
`project_items` enthalten Vorhaben/Aufgaben mit `parent`, `kind`, `notes`, `goal`,
`depends`, `resources`, `status`, `updated`. Auf dem Server ist ein Projekt ein
Arbeitsraum, `project_items` verwenden `parent_id`, `attachments`, `done`, Revision
und eigene Ausführungsverläufe. Lokale Pfade und Ausführungen sind keine übertragbaren
Ressourcen. Zu ergänzen: dauerhafte ID-Zuordnung, explizite Serverbindung, Revisions-
und Offlineabgleich. Lokale Ausführungen dürfen nicht dupliziert werden.

Wissen besitzt bereits UUID-/Revisionsabgleich und Anhang-Opt-in. Geprüft mit zwei
isolierten installierten CLI-Profilen gegen HTTPS: Offlinekonflikte, Wiederholung,
Löschung gegen Änderung, Neustart und Rechteentzug bestanden. Leere Sammlungen
werden bisher nicht übertragen und sind ein gesonderter Ausbaupunkt.

Der damalige Ausgangsstand von Drive besaß eine Ordnerebene, Uploadlimit 64 MB und Listenlimit 1000.
Ein vollständiger Ordnersync ist damit noch nicht vorhanden. Die spätere Nutzung
wird pro Konto/Bereich/Ordner aktiviert; weder Installation noch Tests aktivieren
persönliche Inhalte. Zusatzverschlüsselung bleibt Opt-in; Sync ist kein Backup.

## Wiederholbare Prüfung

- Server: `.venv/bin/pytest -q tests/test_note_sync.py tests/test_files_organization.py tests/test_file_versions.py tests/test_projects.py` gegen eine frische Testdatenbank.
- Native: im Desktop-Repo `files`, `QT_QPA_PLATFORM=offscreen python -m unittest test_wissen_sync test_projects -q`.
- Installierter Notizvertrag: `python scripts/check_note_sync_live.py` erzeugt und entfernt eigene Testkonten und nutzt ausschließlich temporäre Notizbücher.
- Web: `npm --prefix web run build`.

Ausgangsprüfung: 11 Servertests und 20 native Tests bestanden. Der erste Versuch
traf einen abgeschalteten Dev-Postgres, danach einen veralteten Migrationsstand der
alten Testdatenbank. Die erfolgreiche Prüfung lief in einer neuen Wegwerf-Datenbank;
produktive Datenbank und alte Testdaten wurden nicht geändert. Lokale Nachweise:
`.runtime/sync-baseline-fresh.log`, `.runtime/sync-native-live.log`.

## Umsetzung vom 7. Oktober 2026

Die folgenden Ergänzungen sind implementiert; die lokale Laufzeitabnahme wird
separat protokolliert. Persönliche Daten bleiben bis zur Aktivierung unverbunden.

- **Wissen:** Leere Sammlungen werden mit dem bestehenden Notizdienst abgeglichen.
  Sammlungen lassen sich im Web und nativ umbenennen/verschieben. Hintergrund-
  aktualisierung im Browser ersetzt keinen ungespeicherten Entwurf.
- **Projekte:** `/bridge/projects` verwendet dieselben Fachoperationen/Rechte wie
  die Weboberfläche. Native Projekte erhalten eine explizite Serverbindung;
  eigene neue Serverprojekte erscheinen automatisch, geteilte erst nach Auswahl.
  Titel, Notizen, Vorhaben, Aufgaben, Abhängigkeiten, Status und Archiv werden
  abgeglichen. Material-IDs bleiben erhalten; absolute lokale Pfade werden nicht
  übertragen. Servermaterial ist nativ sichtbar. Serverausführungen werden nicht
  als lokale Läufe kopiert; „Auf Server öffnen“ führt zum verbundenen Projekt.
- **Drive:** Die Ordnerhierarchie ergänzt bestehende IDs. Alte Ordner bleiben auf
  der obersten Ebene. Umbenennen/Verschieben verändert keine Dateifamilie.
  Ordner dürfen nur leer in den Papierkorb, Dateien bleiben versioniert.
- **Transport:** `/api/drive/inventory` und `/bridge/drive/inventory` paginieren
  nach stabiler Dateifamilie. Nach Aufnahme folgen Ereignisse ab dem Cursor der
  ersten Seite. `/bridge/drive/changes` verwendet die vorhandenen persistenten
  Events. Events/Marker werden nicht automatisch entfernt. Ungültige Cursor
  erzwingen beim Client eine neue Aufnahme, fehlende bekannte Objekte werden
  niemals als stillschweigende Löschung interpretiert.
- **Wiederholung:** Uploadkennungen sind an Gerät/Konto und Arbeitsraum gebunden,
  einschließlich unveränderlichem Anfragefingerabdruck. Gleiche Anfrage liefert
  dieselbe Version; anderer Inhalt oder veraltete Revision wird abgewiesen.
- **Desktop:** Lumen Files → **Lumen Drive** zeigt Drive in der normalen Listen-/Kachelansicht von Lumen Files.
  Serverbereich wählen, Ordner durchsuchen, hoch-/herunterladen oder **Offline
  verfügbar** wählen. Standardvorschlag ist `~/Lumen Drive`. Ein lokaler Ordner
  lässt sich über **Mit Lumen Drive synchronisieren …** verbinden. Vorschau nennt
  Server, Bereich und lokale Ablage; die Aktivierung erfolgt einmal ausdrücklich.
- **Hintergrund:** Der vorhandene Connector startet isolierte, begrenzte Helfer
  für Projekte und Drive höchstens einmal pro Minute. Drive merkt sich Fehler
  mit wachsender Wiederholpause. Nicht jede Geräteabfrage startet einen Vollscan;
  Inhalte werden nur bei geänderter Dateisignatur neu gehasht. Die App muss zum
  Abgleichen nicht geöffnet bleiben.
- **Konflikte:** Beide Fassungen bleiben erhalten; Auswahl erfolgt nativ.
  Ersetzte/entfernte lokale Dateien liegen in `.lumen-drive/history` im lokalen
  Ordner, Serverfassungen in Versionen/Papierkorb. Wiederherstellungshistorie wird
  nicht stillschweigend bereinigt. Wenig lokaler Platz stoppt weitere Transfers.
- **Bedienung/Werkzeuge:** Serververbindung → **Synchronisation** zeigt die
  vorhandenen Umfänge. `lumen_sync_status` liefert nur Status/Anzahlen;
  `lumen_drive_folders` und `lumen_drive_create_folder` verwenden die gleichen
  Server-Fachoperationen. Sync aktiviert keine KI-Inhaltsfreigabe.

### Bewusste Grenzen

- Ein verbundenes Serverkonto pro Connector-Profil, ein bestehendes Notizbuch
  pro Wissen-Bindung; keine zusätzliche Kontenverwaltung oder zweite Sync-Engine.
- Keine feste 64-MiB-Dateigrenze im neuen Transferkandidaten; Arbeitsraumquota, Speicherbudget und freier Platz gelten weiterhin. 10.000 lokale Einträge pro verbundener Wurzel und 32
  Ordnerebenen. Aktive KDBX-
  Dateien gehören zum Tresorabgleich; Symlinks und verschachtelte Mounts werden
  nicht verfolgt. Überlappende bekannte App-/Sync-Wurzeln werden abgewiesen.
- Automatischer Abgleich bleibt Opt-in; geteilte Projekte benötigen gesonderte
  Auswahl. Alte Clients bleiben nutzbar, bekommen die neue Oberfläche erst mit
  dem Desktopupdate. Drive ist bei der Standardkopplung freigegeben; das Upgrade ergänzt es einmalig
  für bestehende aktive Desktopkopplungen. Ein späterer bewusster Entzug bleibt
  wirksam. Automatische lokale Ordnerbindungen werden dabei nicht eingerichtet.
- Zusatzverschlüsselung bleibt eine Einstellung des bestehenden Speicherziels.
  Der neue Transport setzt sie weder ein noch aus. Wissen/Projekte sind keine
  Ende-zu-Ende-verschlüsselten Datenbestände.
- Die explizite Reihenfolgeverwaltung und native Auswahl neuer Servermaterial-
  verweise sind noch nicht ausgebaut; bestehende Struktur/Verweise bleiben erhalten.
  Bestehende Serverläufe und Zeitpläne werden weiter im Server bedient.
- Die separate 2-vCPU-/4-GiB-VM-Abnahme einschließlich vollständigem Restore bleibt
  ein eigener S-14-Nachweis. Tests auf diesem stärkeren Host beweisen sie nicht.

### Nachweise

Server-Gesamtlauf: **212 bestanden, 10 umgebungsabhängig übersprungen**. Native
Regression: **60 bestanden**. Zusätzliche tatsächliche native Adapter gegen
ASGI/PostgreSQL: Notizen, Projekte und Drive; zwei Profile, Änderungen in beiden
Richtungen, Archiv/Papierkorb, Konflikte, Wiederherstellung, verlorene Uploadantwort,
Bearbeitung während Download, Symlink und verschwundene Wurzel. Zusätzlich
Inventar >1.000 Dateien und Änderung während paginierter Aufnahme.
Browser: Drive-Navigation DE/EN, Notiznachlieferung und Schutz ungespeicherter
Entwürfe mit synthetischen API-Daten. TypeScript/Vite-Build und Ruff bestanden.
Diese Tests sind von der folgenden installierten HTTPS-Abnahme zu unterscheiden.

### Lokale Installation am 07.10.2026

Installiert: API/Worker `5de47f5`, Web `e3b900f`, Desktop `885975c`.
Vor dem Upgrade wurde die bestehende verschlüsselte Recovery-Sicherung erstellt.
Die ursprünglichen Desktopdateien samt Vorher-/Nachher-Hashes liegen lokal unter
`~/.local/state/lumen/desktop-sync-20261007`; Server-Rollback und Hashnachweise
unter `.runtime/sync-release`. Beide Connector-Lieferorte wurden aktualisiert,
der tatsächliche Verbindungsdienst neu gestartet und aktiv geprüft.

`scripts/check_note_sync_live.py` und `scripts/check_desktop_sync_live.py`
bestanden mit installierten nativen Clients gegen HTTPS mit geprüfter CA:
getrennte synthetische Profile, Notizen/Projekte in beiden Richtungen,
Drive-Upload/Download, Webumbenennung, Offlineänderung und Prozessneustart.
Die abschließenden Drive-Vertragstests bestanden (3 Tests). Der installierte
Browserweg zeigt die verschachtelten Ordner, den Pfad und englische Texte;
native Drive-Darstellung/Lebenszyklus wurden separat geprüft. Die Browserprüfung
verwendete eine isolierte Testkonfiguration; die CA-Prüfung erfolgte im HTTPS-Test.
Alle temporären Testkonten wurden entfernt. Keine persönlichen Datenbindungen
wurden aktiviert und nichts wurde zu GitHub gepusht.

Dies ist eine lokale Funktionsabnahme. Die oben genannten S-05-/S-13-/S-14-
Restpunkte bleiben offen; insbesondere ersetzt dieser Host keine kleine VM
und ein erzeugtes Backup noch keinen vollständigen Wiederherstellungstest.

### Drive direkt nach der Kopplung (07.10.2026)

Korrektur `23a0d72`: API-Standardkopplungen erlauben Drive; Migration 065 ergänzt
es einmalig bei bestehenden aktiven Desktopkopplungen. Begrenzte Geräte ohne
Desktopfähigkeit und widerrufene Verbindungen bleiben unverändert. Späteres
Abwählen von Drive bleibt wirksam; Arbeitsraumrollen werden weiterhin geprüft.
Die Webkopplung hatte Drive bereits in ihrer Standardauswahl, die API-Vorgabe
und ältere Bestandskopplungen dagegen nicht.

Desktop: Drive öffnet im normalen Files-Modell mit Tabs, Verlauf, Pfadleiste,
Suche, Kopieren/Einfügen, Drag-and-drop, neuen Ordnern, Umbenennen und Papierkorb.
Der gesonderte Dialog bleibt für Synchronisation/Offline-Einrichtung erhalten,
mit vorausgewähltem Serverordner. Öffnen lädt eine lokale Kopie; automatisches
Zurückschreiben externer Bearbeitungen benötigt weiterhin eine bewusste Offline-
Ordnerbindung. Bereiche bleiben getrennt; Verschieben geht innerhalb desselben
Bereichs, bereichsübergreifend bewusst herunterladen/hochladen.

10 Serverprüfungen (Drive/Rechte/Pairing), 16 native Files-/Drive-Prüfungen und
installierter HTTPS-Rundweg samt rekursivem nativen Ordnerupload/-download
bestanden. Die bestehende persönliche Kopplung wurde ausschließlich lesend auf
Drive-Zugriff geprüft. Keine zusätzlichen persönlichen Ordnerbindungen.
