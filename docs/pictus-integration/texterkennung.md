# Text aus Fotos nach Lumen Notes

Stand 09.10.2026. Lokale Tesseract-Texterkennung (Deutsch/Englisch) ist als eigener
kontrollierbarer Auftrag angebunden. In den Bilddetails lässt sich das Ergebnis
prüfen und korrigieren. Erst „Als neue Notiz in Lumen Notes speichern“ erstellt
eine neue Notiz in der gewählten Sammlung. Quelle, feste Dateiversion und
Erkennungszeit stehen im Text; die normale Notizoberfläche zeigt den Änderungszeitpunkt.
Die Einzel-Freigabe für KI ist ausdrücklich aus, unabhängig von der Sammlungsregel.

Das Original wird nicht verändert. JPEG/PNG werden lokal ausgerichtet, auf höchstens
8 Megapixel normalisiert und auf Weiß komponiert. Tesseract läuft ohne Netz in einem
begrenzten Kindprozess: zwei Threads, 1 GiB virtueller Speicher, 120 CPU-Sekunden und
150 Sekunden Laufzeit. Maximal 1 MiB Ausgabe beziehungsweise 160.000 Zeichen.
Handschrift und schlechte Fotos können Erkennungsfehler liefern; die Vorschau bleibt
editierbar. Keine automatische Erstellung oder KI-Weitergabe.

Vor Verarbeitung, Veröffentlichung und Notizübernahme werden Ressourcenrechte,
Quellversion und Dateizugriff geprüft. Derselbe Übernahmeversuch erzeugt keine
zweite Notiz. Eine ersetzte oder entfernte Quelle wird abgewiesen.

Engine: Tesseract 5.3.0-2 mit Debian-Sprachpaketen 1:4.1.0-2 im Container,
Apache-2.0, Paket-Lizenztexte unter `/usr/share/doc`. Siehe THIRD_PARTY_NOTICES.md.
Keine Laufzeitdownloads. OCR-Modelle und die Bildbearbeitungsmodelle sind unabhängig.

## Nachweise

- 24 Backendtests: echte Texterkennung, manuelle Korrektur, Zeit/Quelle, KI-Sperre,
  Idempotenz, fremder Arbeitsraum, Widerruf vor Veröffentlichung, Import/Aufträge.
- Container ohne Netzwerk, 1 GiB/2 CPUs/read-only: deutsches und englisches
  synthetisches Dokument in 0,26 Sekunden erkannt.
- Go-Ausgabe einschließlich EXIF-orientierter OCR-Datei und unveränderter Quelle.
- Web-Build; Browser: bestehendes künstliches Projektnotizfoto erkannt, Fehler
  korrigiert, ausdrücklich gespeichert und in Wissen geöffnet; „Einzeln gesperrt“
  und Zeitstempel sichtbar. Screenshot `lumen-ocr-wissen-test.jpg` im Demoverzeichnis.

Zusätzlich aktualisiert die Vorschauveröffentlichung bei veränderten Rendererbytes
nun Dateischlüssel, Größe und SHA atomar. Alte Schlüssel bleiben bis zum Commit
lesbar; Speicherquoten berücksichtigen nur den Zuwachs. Dadurch stimmen ältere
Vorschauen nach erneuter Verarbeitung mit ihren gespeicherten Prüfsummen überein.

## Historischer Installationsnachweis vom 09.10.2026

Kombinierter Stand acf6470 mit Web-Reader bis 921164c, API/Worker
`lumen-server-photos-ocr:acf6470`, Web `lumen-server-web-photos-ocr:acf6470`.
102 Python-Dateien im Image hashgleich, API healthy. Zusätzlich 29 Reader-Tests
bestanden. HTTPS-Browser startete OCR auf dem vorhandenen künstlichen
Projektnotizfoto; der echte Worker lieferte den Text. Keine zusätzliche Notiz im
privaten Konto angelegt. Screenshot `lumen-ocr-live.jpg`. Backup und Rückweg in
`system.md`; kein Push. Unabhängiges Review nach Retry-Fix: APPROVE.
