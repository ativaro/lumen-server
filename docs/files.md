# Lumen Drive

Die Server-Oberfläche folgt Panorama und den gemeinsamen Theme-Tokens. Navigation
und aufklappbare Ordner stehen links, Dateien in der Mitte, Vorschau und
Eigenschaften rechts beziehungsweise auf schmalen Ansichten im Dialog.

Drive enthält Nutzerdateien. Gesprächskontext, Gedächtnis, Notizanhänge und
Auftragsergebnisse bleiben in ihren Apps. **In Drive speichern** erstellt bei
Ergebnissen eine unabhängige Kopie. Bestehende berechtigte App-Verweise bleiben
erhalten. [Speicherklassen und Herkunft](storage.md#sichtbarkeit-und-belegung).

## Mit anderen Lumen-Nutzern teilen

Dateiaktionen → **Teilen**, oder einen Ordner öffnen → **Ordner teilen**.
Der Eigentümer gibt die E-Mail eines bestehenden aktiven Kontos auf demselben
Server ein. Das Recht ist **Ansehen und herunterladen** oder **Bearbeiten**.
Öffentliche Links und Einladungen an neue Konten werden damit nicht vergeben.

Empfänger finden die Inhalte unter **Mit mir geteilt**. Ordnerfreigaben umfassen
Unterordner und künftig hinzugefügte Dateien. Private Elternordner, benachbarte
Dateien und andere Lumen-Daten bleiben verborgen. Eigene Dateien bleiben unter
**Meine Dateien**. Freigegebene Dateien bleiben beim Eigentümer gespeichert.

Der Eigentümer entfernt direkte Freigaben im Teilen-Dialog. Geerbter Zugriff
wird mit dem jeweiligen Ordner angezeigt und dort verwaltet. Das Entfernen einer
direkten Dateifreigabe hebt einen zusätzlich geerbten Ordnerzugriff nicht auf.
Der Link kopiert die Adresse der gewählten Datei beziehungsweise des Ordners;
er erteilt selbst keine Rechte. Anmeldung und aktuelle Freigabe sind erforderlich.

Bearbeiten erlaubt Umbenennen, neue Dateiversionen und den Papierkorb. In
freigegebenen Ordnern können Empfänger außerdem Dateien und Unterordner anlegen
und Inhalte innerhalb beschreibbarer Ordner desselben Eigentümers verschieben.
Private Eltern- und Nachbarordner bleiben verborgen. Nur der Eigentümer verwaltet
die Freigaben und ändert das Recht. Änderungen der Rechte und laufende Uploads
prüfen die aktuelle Freigabe; veraltete Freigabekennungen werden abgewiesen.

Dateifreigaben beziehen sich auf die Dateifamilie und bleiben bei neuen Versionen
erhalten. Entzug, Papierkorb oder ein Verschieben aus dem freigegebenen Ordner
beenden den daraus stammenden Zugriff. Desktop-Abgleich verwirft dabei veraltete
Bestandscursor. Bereits heruntergeladene Kopien können nicht zurückgerufen werden.

## Bestehende Funktionen

Upload und Drag-and-drop, Suche, Liste/Raster, Mehrfachauswahl, Favoriten,
geschachtelte Ordner, Umbenennen und Verschieben, wiederherstellbarer Papierkorb,
Versionen und Eigenschaften bleiben erhalten. Reader und Lumen-Kontext prüfen
die Rechte an der konkreten Datei. Empfangene Quellen können persönliche
Lumen-Antworten speisen. Gespräche mit zusätzlichen Lesern erben diese Freigabe
nicht. Server-Verzeichnisse bleiben ein eigener Weg.

## Technische Kompatibilität

Es gibt keine globale Arbeitsraum-Auswahl. Die vorhandenen SQL-Speichergrenzen
`workspace_id`/`memberships` bleiben für Bestandsdaten und bestehende Rechte
erhalten. Neue Freigaben in `drive_shares` erzeugen keine Mitgliedschaft.
Die zusätzlichen RLS-Rechte gelten ausschließlich für normale Nutzerdateien
und freigegebene Ordner. Editorrechte geben keinen Zugriff auf andere App-Daten
oder die Freigabeverwaltung. Nur persönliche angemeldete Nutzer können Freigaben vergeben; Modell-
und Gerätewerkzeuge können diesen Zugriff nicht eigenständig erweitern.

Bestehende `/api/files`- und `/bridge/drive`-Routen sowie Datei-IDs bleiben gültig.
Die Server-App heißt Lumen Drive; der native Dateimanager heißt Lumen Files.

## Prüfung

`tests/test_drive_sharing.py` prüft Einzeldateien, Ordnervererbung, bestehende und
künftige Unterordner, Nicht-Eigentümer, Versionswechsel, Favoriten, Rechteentzug,
geschlossene Downloads, Editorrechte, Abstufung während eines Uploads und Native-Cursor. Such-/Transportverträge bleiben unter
`test_drive_search.py` und `test_drive_sync.py`. Die Browserfälle in
`web/tests/drive-sharing.browser.js` prüfen Eigentümer/Empfänger, Konflikte,
Tastaturfokus, geschützte Ordnerlinks und vier Themes in schmalen/breiten Ansichten.
