# Photos-Bibliothek und Drive-Verzeichnis

Unter den Photos-Einstellungen wählst du einen vorhandenen, beschreibbaren
Drive-Ordner und aktivierst die Bibliothek. Dieser Ordner und seine Unterordner
bestimmen den Inhalt; der physische Speicher für Originale und Vorschauen wird
unabhängig davon unter **Einstellungen → Speicher** zugeordnet.

Bibliotheken sind eigene Ressourcen mit `library_id`, aktuellem Verwaltungsrecht
und Revision. Es gibt keine globale Arbeitsraum- oder Projektauswahl. Eine
neue persönliche Bibliothek gehört zum Konto; bestehende freigegebene Bibliotheken
behalten ihre Rechte. Ordnerwechsel/Deaktivierung verschieben oder löschen keine
Dateien, Alben oder Bearbeitungen. Ein verschwundener Ordner erweitert die
Bibliothek nicht auf ganz Drive. Der persönliche gesperrte Ordner bleibt getrennt.

## Aktuelle Schnittstelle

- `GET /api/photos/settings` liefert `libraries`, `can_create`, `enabled` und
  `available`; mit `?library_id=<uuid>` eine konkret berechtigte Bibliothek.
- `PUT /api/photos/settings` erhält `library_id` (bei Neuanlage `null`),
  `enabled`, `folder_id` und die zuletzt gelesene `revision`. Ein alter
  `workspace`-Parameter ist kein aktueller Bedien- oder Schreibvertrag.
- Aktivieren benötigt einen gültigen Ordner. Fehlendes Verwaltungsrecht,
  eine inzwischen geänderte Revision und ein fremder/ungültiger Ordner werden
  abgewiesen. Neue Uploads und Imports prüfen das Ziel erneut vor dem Schreiben.
- Album- und Originalrechte bleiben eigenständig. Bibliothekszugehörigkeit allein
  erweitert keine Rechte an verknüpften Originalen.
- Formate und aktuelle Grenzen: [Formatweg](formate.md), große Originale:
  [Quell- und Vorschauverarbeitung](../large-sources.md).

Quellen: `server/photo_library.py`, `web/src/photo-settings.tsx`, Migration106.

## Automatische Vorschauen

Der Worker bereitet bestehende und neu hinzugefügte Bilder aktivierter
Bibliotheken automatisch vor, auch ohne geöffneten Browser oder verbundenen
Client. Eine eigene Warteschlange verarbeitet höchstens ein Bild gleichzeitig;
höchstens zwei Aufträge sind vorgemerkt, einer je Konto. Gespräche behalten ihre
eigene Warteschlange und Auftragsgrenzen. Die Galerie liest nur den Fortschritt
und zeigt fertige Vorschauen automatisch an.

Originale, Bibliotheksgrenzen, Zugriffsrechte und Speicherquoten bleiben erhalten.
Gesperrte Fotos, Videos und deaktivierte Bibliotheken werden nicht automatisch
vorbereitet. Analyse, OCR und Bearbeitung bleiben ausdrücklich gestartete
Aktionen. Ein fehlgeschlagenes Bild wird nicht endlos wiederholt; über
„Vorschau erstellen“ kann es erneut versucht werden.

Die bestehenden Bildantworten bleiben `200`/`304`; `ready` und `processed_at`
kennzeichnen verfügbare Vorschauen. Der Browser verwendet weiterhin seinen
vorhandenen Cachevertrag. Die automatische Vorbereitung benötigt dieselbe
Bildverarbeitung und denselben zugeordneten Speicher wie manuelle Vorschauen.
Für Wartungsarbeiten unterbindet `LUMEN_PHOTO_PREVIEWS=false` nach einem
Workerneustart neue automatische Aufträge; bestehende Aufträge laufen weiter.
Ohne diese Einstellung ist die Vorbereitung aktiviert.

Quellen: `server/photo_previews.py`, `server/worker.py`, Migration153.

## Historische Bibliotheksabnahme vom 09.10.2026

Die folgende Abnahme gilt für den damaligen Bibliotheksvertrag (vor der
Umstellung auf eigenständige Bibliothek-IDs), nicht für die alte Arbeitsraumauswahl.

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
