# Fotoimport aus freigegebenen Quellen

Aktueller Quellvertrag: bewusster Import aus einer bereits freigegebenen
Serverquelle. Die nachfolgenden Testzahlen beziehen sich auf den ersten
Importstand vom 09.10.2026; sie behaupten keinen heutigen Installationsstand.

Unter **Lumen Fotos → Importieren** wird eine freigegebene Lumen-Quelle gewählt. Ein relativer Unterordner, rekursive Suche, ein vorhandener Drive-Zielordner und ein vorhandenes Album sind möglich. Die Vorschau persistiert alle gefundenen Dateien mit Größe, Format und Ausschlussgrund. Unterstützte Bilder und Videos folgen derselben [Formatdefinition](formate.md) wie
Upload und Photos-Katalog. Große Originale verwenden den [begrenzten Kopier- und
Vorschauweg](../large-sources.md). Nicht unterstützte Formate und Symlinks werden
mit Ausschlussgrund aufgeführt. Maximal 10.000 Einträge, 32 Ordnerebenen oder 20 Sekunden pro Vorschau; größere Scans werden vollständig abgelehnt, nicht still abgeschnitten.

Ein gewöhnlicher Lumen-Auftrag kopiert die Dateien. Jeder erfolgreiche Datei-/Albumabschluss wird zusammen mit SHA-256 und Dateiverweis gespeichert. Stoppen erhält bereits übernommene Dateien. Fortsetzen verarbeitet nur offene/fehlgeschlagene Einträge. Dateiname, Größe, Inode und Änderungszeit werden geprüft; veränderte Dateien verlangen eine neue Vorschau. Quelle, aktuelle Ressourcenrechte und Ziel werden erneut geprüft. Der Taskzustand und seine Generation begrenzen die Veröffentlichung. Gleiche Bildbytes werden nur innerhalb derselben berechtigten Speicherzuordnung und nur unter geeigneten aktuellen Fotooriginalen wiederverwendet. Namenskonflikte überschreiben nichts.

Wiederverwendet werden Lumen-Quellenzugriff mit `O_NOFOLLOW`, Speicher-/Quota-Mechanismus, RLS, Alben und Auftragssteuerung. Pictus `folderimport/service.go` liefert Ablauf und Scan-/Run-Trennung als Referenz; dessen Hostpfad-/DB-Implementierung wird nicht unverändert übernommen. Die Originalquelle wird nicht verändert.

## Prüfung

- `tests/test_photo_import.py`: 5 erfolgreiche Fälle für Vorschau, echte Byteübernahme und Prüfsummen, Albumzuordnung, wiederholten Scan, Quote/Duplikate, falschen MIME-Typ, Symlinks/Traversal, Fremdarbeitsraum, Quellenentzug, geänderte Datei, Abbruch/Wiederaufnahme, veraltete Worker und Albumlöschung.
- Bestehende Foto-/Bibliotheks-/Quellen-/Projektfoto-/Task-Control-Regressionen zusammen mit den ersten drei Importfällen: 23 bestanden.
- TypeScript/Web-Build und Ruff bestanden; bestehende Vite-Bundle-/kdbxweb-Warnungen bleiben.
- Browser `127.0.0.1:18790`, eigenes synthetisches Testkonto: 6 Bilddateien und 3 ausgeschlossene Dateien in Vorschau; 4 vorhandene Bilder erkannt, 2 neue Dateien übernommen; Bericht zeigt Abschluss und Prüfsummen. Beleg: `lumen-fotos-demo-20261008/lumen-import-test.jpg` im übergeordneten Arbeitsverzeichnis.
- Unabhängiges statisches Review: Album-FK, pessimistische Quota-Prüfung und ungeeignete MIME-Deduplikate korrigiert und mit Regressionen belegt. Bericht-Pagination nutzt feste Seiten, sodass Polling keine nachgeladenen Zeilen entfernt.

## Historischer Restumfang vom 09.10.2026

Der damalige Plan führte große/wiederaufnehmbare Browseruploads, Video-/Sonderformate,
vollständige Pictus-Metadatenmigration, Ordnerhierarchie als Albumstruktur und
große NAS-/Recovery-Abnahme getrennt. Video-/Sonderformate und große Originale
sind inzwischen im oben verlinkten Format-/Quellvertrag beschrieben. Daraus
folgt keine Abnahme einer vollständigen Pictus-Migration oder jedes NAS. Aktuell werden Dateien in einen gewählten vorhandenen Drive-Ordner kopiert; Quell-Unterpfade bleiben im Bericht. Es wurde keine private Quellfreigabe eingerichtet oder ein privater Bestand importiert.

## Automatische Vorschauen und Wiederaufnahme

Nach der Byteübernahme erstellt derselbe stoppbare Importauftrag die fehlenden Vorschauen mit dem bestehenden begrenzten Bildprozessor. Originale und Vorschauen werden pro Datei veröffentlicht, generationsgebunden. Bereits übernommene Originale bleiben bei Abbruch erhalten. Die reine Vorschau-Wiederaufnahme benötigt die ehemalige NAS-Quelle nicht mehr. Bericht und Fortsetzen berücksichtigen fehlende Vorschauen. Nicht veröffentlichte Storage-Objects haben task-/generationsspezifische Keys und werden nach Fehler/Abbruch/Recovery zur sicheren Bereinigung vorgemerkt.

Zusatztest: Abbruch während der Vorschau, Originale erhalten, Quelle anschließend getrennt, Fortsetzen repariert beide Vorschauen. Import- und Foto-Suite zuvor 15 bestanden; abschließender Importlauf nach Reviewfix siehe Runtime-Nachweis. Gemeinsame Foto-/Quellen-/Auftrags-/Wissensfreigaben-Regression protokolliert in `.runtime/photos-expansion-tests.log`.
