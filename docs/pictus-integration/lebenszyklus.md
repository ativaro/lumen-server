# Foto-Versionen, Papierkorb und aktuelle Ansichten

Stand 09.10.2026. Die vorhandenen Drive-Dateien bleiben unveränderliche Versionen.
Eine neue Version übernimmt die Familie und damit manuell gepflegten Bildtext,
Bewertung, persönliche Favoriten und Albumzuordnungen. Vorschau, Personen und
Motive beziehen sich dagegen auf die genaue Dateiversion: alte Ergebnisse werden
nicht als Ergebnisse der neuen Datei angezeigt. Explizite Drive-Versionsverweise
bleiben weiterhin auf ihre bisherigen Originalbytes gerichtet.

## Änderung an der Weboberfläche

Der vorhandene Ereignisstrom aktualisiert das Foto-Raster, Alben-/Ortszähler,
Entdecken und offene Bilddetails nach Dateiereignissen und abgeschlossenen
Aufträgen. Ereignisse werden über 250 ms zusammengefasst; Wiederverbindung löst
eine neue Abfrage aus. Bisher geladene Rasterseiten werden mit aktuellen Rechten
neu gelesen. Fehler verbergen das bisherige Raster. Ersetzte/entfernte offene
Versionen werden geschlossen; ungültige Mehrfachauswahlen werden verworfen.
Eine extern wiederhergestellte Datei bleibt nicht als geöffnetes Papierkorbfoto
stehen. Neue Vorschaugenerationen und manuelles Neuladen erlauben nach einem
Bildladefehler erneut die Anzeige der Kachel.

Keine neue Verbindung und kein zusätzlicher Polling-Timer: die bestehende
Server-Ereignisverbindung wird wiederverwendet. Kein Modell, keine Migration,
keine neue Bibliothek. Bereits offene Vergleichslisten behalten ihre bewusst
gewählte Momentaufnahme; Aktionen prüfen weiterhin die Dateirevision. Rückblicke
und Vergleichsübersichten werden beim erneuten Öffnen frisch geladen.

## Nachweise

- Acht gezielte Backendtests für Lebenszyklus, Organisation, Bibliothek und
  verschlüsselten externen Speicher bestanden.
- Neuer Test: alte/neue Bytes, zurückgewiesene alte Vorschau, keine alten
  Gesichts-/Motivtreffer, Album/Favorit/Bildtext/Bewertung erhalten, veraltete
  Revision abgewiesen, Papierkorb/Restore und Album entfernen/löschen ohne
  Löschen des Originals. Analyseergebnisse als kontrollierte Fixture,
  echte Vorschauerzeugung und echter Worker.
- Externer Speicher: fehlende Volumekennung sperrt Vorschau und Auftrag;
  nach Wiederherstellung sind Original/Vorschau lesbar und ein neuer Auftrag
  erfolgreich. Der vorherige fehlgeschlagene Auftrag bleibt nachvollziehbar.
- Browser mit echter Test-API/SSE: externe Umbenennung erscheint automatisch,
  Ersetzung schließt die alte Bildansicht, Papierkorbzahl aktualisiert sich,
  externe Wiederherstellung schließt die alte Papierkorbansicht.
- Browserfixture mit 180 synthetischen Einträgen: Aktualisierung erhält drei
  geladene Seiten, ein 403 entfernt alte Rasterkacheln. Web-/TypeScript-Build.

## Noch offen

Dauerhaftes Löschen mitsamt Ableitungen und Speicherfreigabe ist nicht implementiert.
Papierkorb und Album entfernen sind keine endgültige Dateilöschung. Sehr viele
bereits geladene Seiten verursachen bei Aktualisierung entsprechend mehr Abfragen;
eine spätere Anker-/Bereichsabfrage kann dies begrenzen. Physische NAS-Ausfälle
wurden mit der Volumekennung simuliert, kein echtes Laufwerk getrennt.

## Installation und Live-Prüfung

Web `lumen-server-web-photos-lifecycle:d01083b`, einschließlich Gedächtnis-Webstand.
API/Worker unverändert `lumen-server-memory-review:3b457bb`; API/DB healthy.
Nach Zusammenführung Web-Build und Lebenszyklustest erneut bestanden.
Live-HTTPS mit zwei Browser-Tabs: Demo-Bergsee in Drive vorübergehend umbenannt;
neuer Name erschien im bereits geöffneten Fotos-Raster ohne Reload. Originalname
anschließend in Drive zurückgesetzt und auch in Fotos automatisch sichtbar.
Keine Bildbytes geändert. Screenshot:
`/home/user/Documents/work/lumen-fotos-demo-20261008/lumen-fotos-lifecycle-live.jpg`.
Manifestbackup `.runtime/photos-lifecycle-backup-20261009-164906/`.
Nur Web neu gestartet, keine Migration/DB-Strukturänderung, kein Push.
