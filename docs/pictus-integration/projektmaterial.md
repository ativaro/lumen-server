# Fotos als Projektmaterial

Stand: 08.10.2026. D1 verwendet bestehende Projekteinträge und deren Materialliste;
keine neue Tabelle, Queue oder Kontext-Engine.

- Beim Foto: **In Projekt anheften** → Projekt, Vorhaben oder Aufgabe wählen →
  **Foto als Material anheften**. Anschließend direkt zum Material springen.
- Im Projekt: **Material → Fotos hinzufügen**, Dateiname suchen, Vorschau wählen,
  anheften und speichern. Foto anklicken öffnet das Original in Lumen Fotos.
- Verknüpft werden Datei-ID und Dateiversion. Keine Kopie, kein Verschieben und
  keine zusätzlichen Freigaben. Projekt- und Originalrechte bleiben getrennt.
  Eine neue Referenz muss die aktuellen erlaubten Originale verwenden.
- Fotos bleiben visuelles Material. Weder Bildbytes noch Foto-Titel/IDs werden
  durch diese Anhänge in den Modellkontext geschrieben. Der Text-Kontextpfad
  bleibt auf die bisherigen Typen beschränkt. Bildverständnis ist weiterhin D2.
- Vor manuellem Start und Aktivierung/Ausführung einer Projekt-Automation wird
  die Fotoreferenz erneut geprüft. Fremde, gelöschte, ersetzte und im Papierkorb
  liegende Dateien gelten nicht als verfügbares Material. Keine automatische
  Aktualisierung auf eine neue Version. Alte Verweise bleiben entfernbar.
- Lesezugriff erlaubt Vorschau/Öffnen, aber keine Materialänderung. Gesperrte
  private Fotos sind keine Drive-Fotos und tauchen nicht im Auswahldialog auf.
- Der historische native Projektabgleich behielt `server_attachments` einschließlich
  `kind=photo` bei. Aktuelle Desktop-Projekte öffnen die Server-App; diese alte
  Transportbeschreibung ist kein zweiter nativer Projekteditor.

## Nachweise

`tests/test_project_photos.py` prüft Konto-/Projektgrenzen, Schreibrechte und
Rechteentzug, feste Version, Ausschluss aus Modellkontext, Austausch der Quelle
und Entfernen veralteter Verweise. Bestehende Projekt-, Automations-, Sync-,
Kontext-, Foto-, Sammlungs- und Sperrordner-Tests werden mitgeprüft.

`scripts/check_photo_material_browser.cjs` prüft an einer getrennten echten
lokalen API mit synthetischen Bildern den Hin-/Rückweg, Suche, Speichern und
Neuladen, doppelte Zuordnung, Entfernen ohne Originalverlust, DE/EN bei
320/390/768/1440 px und Tastaturfokus nach Dialogschluss.

Der Erststand wurde mit JPEG/PNG und maximal 20 Materialeinträgen geprüft.
Die heutige Bibliothek unterstützt zusätzlich den [erweiterten Formatweg](formate.md);
eine Materialreferenz allein erzeugt weiterhin keine automatische Bildanalyse.
Keine bereichsübergreifende Freigabe, kein historischer Foto-Viewer, keine
automatische Analyse. Eine fehlende Vorschau verhindert das Öffnen eines noch
verfügbaren Originals nicht. Die Produktionsbibliothek wird für Tests nicht verändert.

## Historischer installierter Stand vom 08.10.2026

08.10.2026, nach Integration von Gedächtnis/Verbindungsoptionen `065203b`:

- Implementierung `26f43df`, gemeinsamer Quellstand `b66e73f`, zusätzlicher
  nativer Sync-/Replay-Test `9ed9c08`.
- 37 gemeinsame Backendtests grün (Projekte, Automation, nativer Sync, Kontext,
  Fotos, Sammlungen, gesperrter Ordner, Pairing, Memory-Sync). Zusätzlicher echter
  Bridge-Roundtrip grün. TypeScript/Vite und Ruff grün.
- Browserpfad auch mit Produktions-CSP grün; bestehende Lightbox-Prüfungen
  einschließlich Wischen, Drehen, Fehleranzeige und verschachteltem Dialog grün.
- API/Worker: `lumen-server-photo-material:b66e73f`, direkt auf
  `lumen-server-memory-choices:065203b` mit ausschließlich `projects.py` ersetzt.
- Web: `lumen-server-web-photo-material:b66e73f`. API healthy, Worker und Web
  running; keine Datenbankmigration. Vor Neustart keine laufenden/queued Aufträge.
- HTTPS-Hashes stimmen mit dem lokalen Build überein:
  `index-BXZ2sKTg.js` = `8ed545725e8268dbd68f10bd704c1dd646c92e446683316598febe07324d2142`,
  `photos-CvSR7_sx.js` = `c508900d0e1fc9c4e060607a8314d3385c81d15199881e001ec1c31b65bd937f`.
- API/Worker-Hash von `projects.py`:
  `d9784e20f2a83878aeefa6f92d172a00f9cc4d139f211699b2952ec35501c4a0`.

Backup des vorherigen Compose-Overrides und der Image-/Containerkennungen:
`lumen-server/.runtime/photo-material-backup-20261008-170014/`.
Vorherige Images waren `lumen-server-memory-choices:065203b` (API/Worker) und
`lumen-server-web-memory-choices:065203b` (Web). Bei Rollback nur die betroffenen
Imagefelder ändern, spätere Konfiguration erhalten. Sobald Foto-Referenzen in
Projekten gespeichert wurden, die kompatible Backend-Version beibehalten:
der alte Projektcode kann `kind=photo` noch nicht verarbeiten. Keine Verweise
zum Zweck eines Rollbacks automatisch löschen.

Die Produktionsprüfung umfasst installierten Code, ausgelieferte Webdateien
und Dienstzustand. Die Bedienprüfung verwendet eine getrennte lokale Datenbank,
keine privaten Produktionsfotos. Kein Push.
