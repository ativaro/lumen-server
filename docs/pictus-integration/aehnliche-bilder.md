# Visuell ähnliche Fotos vergleichen

Stand 09.10.2026. In den Bilddetails führt „Ähnliche Bilder vergleichen“ zu einer
großen Vergleichsansicht. Ausgangsfoto und höchstens 30 Vorschläge stehen mit
Dateiversion, Größe und Originaldownload nebeneinander. Es gibt keine
vorausgewählte Aktion. Albumzuordnung und bestätigtes Verschieben in den
wiederherstellbaren Papierkorb verwenden die bestehende Lumen-Mehrfachauswahl.

Neue Vorschauen berechnen lokal einen 128-Bit-Fingerabdruck der horizontalen und
vertikalen Helligkeitsunterschiede auf 9×9 Bildpunkten. Transparenz wird weiß
komponiert; ein Helligkeitsbereich unter 24/255 wird als zu strukturarm ausgelassen.
Kandidaten haben höchstens zehn abweichende Bits und ein ähnliches Seitenverhältnis
(±10 Prozent). Bytegleiche Dateien bleiben im separaten Duplikatbereich.

Das ist ein einfacher Strukturvergleich, keine semantische Suche oder Aussage über
Identität. Farbvarianten und leichte Helligkeitsänderungen können passen;
starke Ausschnitte, andere Perspektiven und Details können übersehen werden.
Unähnliche Inhalte können ähnliche Strukturen haben. Die Oberfläche bezeichnet
Treffer deshalb als Vorschläge. Originale werden nicht verändert. Kein Modell,
keine Netzwerkverbindung und keine neue Abhängigkeit für die Vergleichsdaten.

## Bestehenden Bestand vorbereiten

Unter Duplikate → Lokale Vergleichsdaten werden vorbereitete und fehlende Fotos
gezählt. Eine ausdrückliche Aktion legt höchstens zehn bestehende Fotoaufträge an.
Einzelne Aufträge zeigen Dateinamen und bleiben stopp-/wiederholbar. Die normalen
Auftragsgrenzen gelten. Die Notiz-/KI-Freigaben werden nicht verändert.

Jede Anfrage ist atomar und idempotent; ein Retry nach verlorener Antwort liefert
dieselben Aufträge. Bereits versuchte Dateien blockieren spätere Batches nicht.
Fehler werden über den betreffenden Auftrag gezielt wiederholt. Ein Einzelbild
lässt sich direkt in seinen Bilddetails vorbereiten. Strukturarme Bilder gelten
als vorbereitet, liefern aber keine Vergleichstreffer.

Ressourcenrechte/RLS und aktuelle, nicht im Papierkorb liegende Originale werden vor
Abfrage und Verarbeitung geprüft. Die bestehende Veröffentlichungssperre bei
Abbruch, Versionswechsel oder Rechteentzug bleibt erhalten. Vergleichsdaten sind
an die feste Dateiversion gebunden und stehen in ihren Vorschau-Metadaten.

## Nachweise

- 18 gezielte Backendregressionen für Fotos/OCR/Organisation/Ähnlichkeit; danach
  beide Ähnlichkeitstests nach dem Fehlerfortschritt-Fix erneut bestanden.
- Echte Vorbereitung mit zwölf PNG-Dateien: Batchlimit, fremdes Konto, verlorene
  Antwort nach Fertigstellung, Papierkorb und veraltete Version.
- Zehn defekte neue Dateien vor einer gültigen alten Datei: nächster Batch erreicht
  das gültige Foto, keine endlos wiederholte Fehlerserie.
- Go: Helligkeitsvariation, verkleinertes JPEG, unterschiedliche Struktur,
  strukturarmes transparentes Bild und bisherige EXIF-/Masken-/Vorschauregressionen.
- Web-Build; Browser: aufgehellte Testvariante gefunden, Vergleich geöffnet,
  Escape/Rückfokus/Wiederöffnen, manuelle Auswahl/Bestätigung/Papierkorb/Restore.
  Nach erfolgreicher Aktion bleibt der Fokus an der Vergleichsüberschrift.
  Bei 360 Pixeln keine horizontale Überbreite des Vergleichsdialogs.
- Unabhängige statische Prüfung nach Fixes: APPROVE.

Noch keine breite Erkennungsqualifikation an privaten Fotobeständen; die
vorbereiteten Testdaten sind synthetisch. Sehr große Bestände benötigen weitere
Vorbereitungsschritte und gegebenenfalls eine spätere Indexoptimierung.

## Historischer installierter Stand vom 09.10.2026

Am 09.10.2026 aus b4c0841 installiert: API/Worker
`lumen-server-photos-similar:b4c0841`, Web
`lumen-server-web-photos-similar:b4c0841`. Alle 103 Python-Dateien im Image
gegen den sauberen Worktree abgeglichen. API/DB healthy; Web-Reader, OCR und lokale
Bearbeitungsmodelle erhalten. Keine Migration oder Berechtigungsänderung.

Im HTTPS-Browser die vorhandenen sieben Demo-Fotos ausdrücklich vorbereitet;
alle sieben Aufträge im installierten Worker erledigt. Der Vergleich des
Bergsees findet seine Schwarzweißvariante und zeigt beide Originale ohne
Vorauswahl nebeneinander. Kein Foto gelöscht. Screenshot:
`/home/user/Documents/work/lumen-fotos-demo-20261008/lumen-aehnliche-live.jpg`.

Manifest-/DB-Backup vor Installation:
`lumen-server/.runtime/photos-similar-backup-20261009-143925/`.
Vorherige Images: `lumen-server-photos-series:43affe8` und
`lumen-server-web-photos-series:43affe8`. Kein Push.
