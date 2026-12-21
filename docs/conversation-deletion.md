# Gespräche löschen

In „Letzte Gespräche“ steht bei eigenen persönlichen Assistentengesprächen
„Löschen“. Eine kurze Rückfrage nennt das Gespräch und erklärt, dass ausdrücklich
gespeicherte Gedächtnis-Einträge und Dateien erhalten bleiben. Abbrechen und Escape
schließen die Rückfrage; eine erfolgreiche Löschung entfernt auch ein geöffnetes
Gespräch. Ein noch nicht gesendeter Entwurf bleibt im Eingabefeld.

Die Rückfrage funktioniert auch aus dem schmalen Navigationsmenü. Texte und
Fehlermeldungen sind auf Deutsch und Englisch vorhanden. Fremde und gemeinsam
besessene Projektgespräche bieten diese Aktion nicht an.

## Vertrag

`DELETE /api/conversations/{conversation_id}` benutzt die bestehende Sitzung,
CSRF-Prüfung, Gerätefreigabe für Aufträge und ursprünglichen Leserechte. Die
Gesprächsliste liefert `can_delete`; der Server prüft die Rechte erneut.

- `200 {"ok":true}`: alle Züge und Teilaufträge des eigenen Gesprächs sind entfernt.
  Wiederholen mit derselben Identität ist unschädlich.
- `404`: fremdes, gemeinsam besessenes oder nicht vorhandenes Gespräch; auch
  einzelne Folgezugs- und Teilauftrags-IDs sind kein Löschziel.
- `409`: mindestens ein Zug oder Teilauftrag ist noch aktiv oder gehört einer
  anderen Person. Es wird nichts teilweise entfernt. Die Person kann eine aktive
  Antwort stoppen oder ihr Ende abwarten und es danach erneut versuchen.

Fortsetzung und Löschung verwenden dieselbe vorhandene Schreibsperre. Die Familie
ermittelt die vorhandene Funktion `lumen_family`; es entsteht kein neuer Lauf-Weg.

## Speicherung und Sichtbarkeit

Der bestehende Papierkorb betrifft Dateien und andere eigene Objekttypen; er hat
keinen passenden Vertrag für Gespräche. Gewöhnliches `tasks.dismissed` reicht
nicht: Diagnostik darf solche Aufträge weiterhin lesen. Deshalb ergänzt Migration
315 den booleschen Löschmarker `conversation_deleted` mit konstantem Standardwert
`false` und zwei Leseregeln. Sie schreibt keine bestehenden Datensätze um.

Eine bestätigte Löschung setzt für die ganze Familie `dismissed` und den Marker
in einer Transaktion. Gesprächs-/Auftragslisten, Suche, direkte Verlaufs-, Ereignis-
und Werkzeugabrufe sowie Lumens Gesprächswerkzeuge verbergen diese Aufträge.
Benachrichtigungen und Projektverweise auf das Gespräch werden ebenfalls verborgen.
Dateileser behalten ihren vorhandenen Zugriff auf gespeicherte Ergebnisdateien.

Das ist eine **logische Löschung**, keine physische Datenvernichtung. Es gibt
keine Wiederherstellen-Aktion und keinen neuen Papierkorb. Ursprüngliche Zeilen,
ausdrücklich gespeicherte Gedächtnis-Einträge und Dateien bleiben in der Datenbank bzw.
im Speicher. Gewöhnliches Ausblenden in der Diagnostik bleibt unverändert.

## Prüfungen

`tests/test_conversation_delete.py` prüft zwei Personen, Folgezüge und Teilaufträge,
Listen/Suche/Werkzeuge, direkte Zugriffe, erhaltene Gedächtnis-Einträge und Dateien,
aktive Zustände, CSRF, Wiederholung und gleichzeitige Fortsetzung.
`web/tests/conversation-delete.browser.js` prüft den Browserweg mit lokalen
API-Fixtures, Deutsch/Englisch, Entwürfe, Tastaturfokus und alle vier Themes bei
1440 und 390 Pixeln sowie Englisch bei 320 Pixeln. Zusätzlich ist der Ablauf mit
dem nativen Backend und einer eigenen Wegwerf-Datenbank zu prüfen.
