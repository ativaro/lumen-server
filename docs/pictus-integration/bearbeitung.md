# Bearbeitung als neue Variante

Bilddetails → Bearbeitung und Varianten → Bild bearbeiten. Drehung im
Uhrzeigersinn, Prozent-Ausschnitt nach der Drehung, Helligkeit, Kontrast und
Sättigung. „Neue Variante erstellen“ startet einen kontrollierbaren Auftrag.
Sein Ergebnis ist eine neue PNG-Datei im Quellordner, eigenes Original mit
Vorschauen. Ursprüngliche Bytes/Fassung bleiben unverändert. Rezept, Renderer
und Quelle werden in photo_variants festgehalten; Quelle und Ressourcenrechte werden
beim Start und der atomaren Veröffentlichung geprüft. Quelllöschung blockiert
nicht wegen eines historischen Quellenverweises. Bearbeitungsschritte sind in
der Oberfläche sichtbar. Vergleich nutzt die wirklichen Original-/Ergebnisbytes
mit gemeinsamem Zoom und relativer Scrollposition, keine CSS-Simulation.

Die Quelle ist eine konkrete Dateiversion, kein beweglicher Verweis auf eine
später ersetzte Fassung. Export ist genau die gespeicherte Variante. Varianten
sind über Lumen Fotos/Drive normal umbenennbar und in den Papierkorb verschiebbar.
Rezept zurücksetzen setzt nur die noch nicht gestarteten Eingaben zurück.

Bewusste Grenze dieses Schritts: JPEG/PNG bis 64 MiB/40 MP, höchstens 8 Bit.
Eingebettete ICC-/Gamma-/Chromatizitätsprofile werden mit verständlichem Fehler
abgewiesen, solange verwaltete Farbkonvertierung nicht qualifiziert ist. Kamera-,
Standort- und Personenmetadaten werden nicht ins bearbeitete PNG kopiert. Dies
ist keine abgeschlossene Format- oder Farbmanagement-Abnahme von F2/B7.

Prüfungen 09.10.2026: 23 Backendtests (Varianten, bestehende Vorschauen, Import,
Task-Control), echte Go-Decoder-/Bearbeitungstests mit Alpha, Drehen, Crop,
Farbrezept und unzulässigem Profil. Der Browser erzeugte beim synthetischen
Bergseefoto eine echte Schwarzweiß-Variante; Original und Variante im synchronen
Vergleich sichtbar. Screenshot lumen-fotos-demo-20261008/lumen-bearbeitung-test.jpg.
Unabhängige damalige Prüfung: interne Speicherzuordnung im Variantenlink korrigiert. Kein Push.

Nachtrag: zusätzlicher Test für Abbruch und Quellversionwechsel vor Publish bestanden.
Installiert in photos-variants:fafe0df, Migration093, API healthy.

## Lokale Modelle (09.10.2026)

Bilddetails → Mit lokalen Modellen bearbeiten bietet Freistellen (U²-Net),
2×/4× Hochskalieren und Rausch-/Unschärfekorrektur (Real-ESRGAN general-x4v3,
mit einstellbarer Rauschminderung). Die Ausgabe bleibt eine neue PNG-Variante;
Modellnamen und SHA256 werden zusätzlich zum Rezept festgehalten. Kein Upload,
kein Nachladen zur Laufzeit. Quellprojekte, Revisionen, Lizenzen und gepinnte
Gewichte stehen in THIRD_PARTY_NOTICES.md und deploy/fetch_photo_edit_models.py.
Die Architekturdateien sind aus den jeweiligen Projekten übernommen, nicht neu
nachgebaut; der Image-Bau überführt sie mit den Gewichten nach ONNX, ausgeführt
werden sie von `lumen-photo-ai` auf ONNX Runtime, ohne Python.

Grenzen: JPEG/PNG bis 8 MP Eingabe, höchstens 40 MP Ausgabe, 15 Minuten pro
Modelllauf. CPU mit zwei Threads, getrenntem Prozess, Dateisystemgrenzen und ohne
Netzwerk. Stoppen/Widerruf beendet den Prozess; nur der aktuelle Auftrag darf
veröffentlichen. Farbprofile werden für diese Modelloperationen mit LittleCMS
nach sRGB umgerechnet; unqualifizierte 16-Bit-/Gamma-Eingaben bleiben abgewiesen.
PNG-Transparenz einschließlich Paletten-tRNS bleibt erhalten. EXIF/GPS und
Kamerainformationen werden vor dem PNG-Export ausdrücklich entfernt.

Qualifikation: drei Operationen mit echten gepinnten Gewichten; 13 Foto-/Edit-
Backendtests und 12 Import-/Task-Control-Regressionen bestanden. Zusätzliche
Alpha-/GPS-Regression durch alle drei Modelle: fünf Edit-Tests bestanden.
Offline-Container mit 2 GiB RAM und 2 CPUs: 3200×2400 → 6400×4800 in 101,5 s,
gemessener Kindprozess-Spitzenbedarf rund 507 MiB. Freistellen des synthetischen
1254×1254-Personenbilds: rund 1,4 s, 752 MiB. Das sind Einzelmessungen auf dem
Entwicklungsrechner, keine Zeitgarantien. Browser startete einen echten Auftrag
und zeigte die gespeicherte transparente Variante im Vergleich.

Zum Modell-Rollout noch offen (Maskenkorrektur siehe folgenden Nachtrag):
Ausschnittvorschau vor dem Hochskalieren, gesonderte optionale Gesichtsrekonstruktion
und breitere Qualitäts-/Farbqualifikation. Automatisches Freistellen kann feine
Konturen oder Gegenstände falsch zuordnen. Modellverbesserung kann Details ändern;
der Vergleich mit dem erhaltenen Original ist Bestandteil der Bedienung.

Installiert: API/Worker `lumen-server-photos-ai:f3cc83c`, Web
`lumen-server-web-photos-ai:f3cc83c`. Echter HTTPS-Browser startete Freistellung
von 03-freunde.png; installierter Worker veröffentlichte erfolgreich eine
separate Variante. API healthy. Backup samt DB unter
`.runtime/photos-ai-backup-20261009-094420/`. Kein Push.

## Maskenkorrektur

Bei Freistellern und korrigierten Masken öffnet „Maske korrigieren“ eine eigene
Pinselansicht. Entfernen/Wieder sichtbar machen, Radius, letzte Markierung
zurücknehmen und Änderungen verwerfen sind auch per Tastatur bedienbar.
Speichern erzeugt eine neue Variante mit Markierungen im Rezept. Alpha im PNG
ist die dauerhafte Maske; verborgenes RGB bleibt für spätere Korrekturen erhalten.
Kein erneuter Modelllauf und kein Zugriff auf inzwischen entfernte Eltern nötig.

Die Vorschau dekodiert gezielt die von Lumen erzeugten 8-Bit-RGB(A)-PNGs ohne
Canvas-Premultiplikationsverlust. Alle fünf PNG-Filter und Größenbegrenzungen
sind geprüft. Pinselkreise verwenden dieselben Pixelkoordinaten wie der Go-Export.
Begrenzt auf 8 MP, 1000 Markierungen und 200 Millionen mögliche Pixelbesuche pro
Speicherung. JPEG-Vorschauen zeigen Transparenz auf einem Schachbrett; PNG-Export
bleibt transparent. Bereits vorhandene JPEG-Vorschauen bleiben bis zur erneuten
Verarbeitung unverändert. Variantenliste enthält bis zu 100 aktuelle Ergebnisse
über höchstens 16 Ableitungsschritte; tiefere Ketten bleiben einzeln bearbeitbar.

Prüfungen: 27 Backendtests mit echten Modellgewichten, Go-Pixel-/PNG-Roundtriptests,
Node-Decoderprüfung, Web-Build und unabhängige lesende Prüfung bestanden.
Browser: Entfernen/Wiederherstellen/Rücknehmen, Auftrag speichern, neue Variante
erscheint beim Ausgangsbild und kann erneut bearbeitet werden. Screenshot:
`lumen-fotos-demo-20261008/lumen-maskenkorrektur-test.jpg`.
