# Photos-Verzeichnis (09.10.2026)

Bestätigte Bedienung: In **Einstellungen → Arbeitsraum → Photos** aktiviert die
Arbeitsraumverwaltung Photos und wählt einen vorhandenen Drive-Ordner aus.
Dieser und seine Unterordner sind Bibliothek und Speicherziel. Fotos außerhalb
bleiben in Drive/Reader zugänglich; Doppelklick in Drive öffnet dort Reader.

Die Auswahl ist ein logischer Drive-Ordner. Sie ändert keinen physischen
Speicherpfad und kopiert oder verschiebt keine vorhandenen Dateien. JPEG/PNG
bleiben die aktuell unterstützten Bibliotheksformate. Der persönliche,
clientseitig verschlüsselte gesperrte Ordner bleibt separat und auch bei
deaktivierter Bibliothek erreichbar.

Neue bzw. bisher nicht konfigurierte Arbeitsräume zeigen die Einrichtung.
Es wird kein Ordner erraten und kein Altbestand automatisch umsortiert.
Ordnerwechsel/Deaktivierung bewahren Originale, Alben und Bearbeitungen.
Ein gelöschter/fehlender Ordner erweitert niemals die Bibliothek auf ganz Drive.

## Vertrag und Prüfung

- Migration `094_photo_library.sql`: arbeitsraumbezogene Auswahl mit RLS,
  zusammengesetztem Fremdschlüssel und Revisionsschutz. SQL-Funktion prüft
  maximal 32 aktive Vorfahren; Katalog, Zähler, Orte, Personen, Motive,
  Ähnlichkeit, Duplikate, Rückblicke und Varianten verwenden denselben Filter.
- `GET/PUT /api/photos/settings?workspace=…`: Lesen für Bereichsmitglieder,
  Ändern nur für Manager. Aktivierung ohne Ordner: 422; Konflikte: 409;
  fremder/nicht verfügbarer Ordner: 404. PUT enthält die zuletzt gelesene Revision.
- Foto-Detail, Vorschau und neue Aufträge prüfen die aktuelle Zugehörigkeit.
  Worker prüfen erneut vor Veröffentlichung. Konfiguration, Ordneränderung und
  Veröffentlichung teilen die bestehende Arbeitsraumsperre.
- Import verwendet standardmäßig den Bibliotheksordner; nur dessen Unterordner
  sind alternative Ziele. Duplikate außerhalb verhindern keinen Import in die
  Bibliothek. Fortsetzen und Schreiben prüfen das Ziel erneut.
- Uploads aus Photos verwenden die bestehende Datei-API mit `photos=true`.
  Zielprüfung vor dem Lesen und unmittelbar vor dem Datenbank-Commit;
  allgemeine Drive-Uploads bleiben unverändert.
- Datei-, Ordner- und Einstellungsereignisse aktualisieren Photos. Ein
  Konfigurationswechsel verwirft den gerenderten Bibliothekszustand.

Automatisierte Regressionen: Rollen, fehlende/fremde Ordner, Revisionskonflikt,
Unterordner, Verschieben aus der Bibliothek, Wechsel/Deaktivierung,
Reader-Zugriff außerhalb, Import-Duplikate, Upload-/Worker-Prüfung vor Commit,
10 001 Fotos mit Pagination sowie bestehende Fotoverarbeitung.

Verifiziert: 28 gezielte Foto-Tests bestanden (einschließlich 10 001 Bilder),
16 zusätzliche Drive-/Upload-/Importprüfungen bestanden, eine vorhandene
umgebungsabhängige Prüfung übersprungen. Weitere Analyse-/OCR-/Varianten-/
Projektregressionen im kombinierten Lauf bestanden; drei vorhandene
Modelltests übersprungen. Browser: Aktivierung, persistierte Auswahl,
Unterordnerbild in Photos und Doppelklick außerhalb nach Reader geprüft.

Lokal installiert: API/Worker `lumen-server-photos-directory:f0ccbe6`, Web
`lumen-server-web-photos-directory:f0ccbe6`. Migration 094 und installierter
Quellhash geprüft; API/DB healthy, Worker/Web laufen. Manifest und Datenbank
vorher gesichert unter
`lumen-server/.runtime/photos-directory-backup-20261009-192327/`.
Die HTTPS-Einstellungen zeigen die aktivierbare Bibliothek und vorhandenen
Drive-Ordner. Die reale Ordnerwahl bleibt beim Nutzer; es wurden keine echten
Dateien umsortiert. Browsernachweis:
`lumen-fotos-demo-20261008/photos-verzeichnis-live.png`. Kein Push.
