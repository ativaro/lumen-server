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

## Dateien endgültig löschen

Öffne im Browser **Drive → Papierkorb**. Bis zur Bestätigung kannst du die
Dateien wiederherstellen.

- Für eine Datei wähle im Menü der Datei **Endgültig löschen**. Du findest
  dieselbe Aktion im Datei-Einblick und nach Auswahl mehrerer Dateien.
- **Papierkorb leeren** umfasst deinen gesamten persönlichen Papierkorb,
  einschließlich der dortigen Ordner, auch bei einer Suche oder auf weiteren
  Seiten. Projekte, Fotobibliotheken und fremde Inhalte bleiben erhalten.
- Prüfe Namen, Anzahl der Versionen und betroffene direkte Freigaben. Erst
  **Endgültig löschen** entfernt alle aufgeführten Versionen unwiderruflich
  aus Drive. Mit **Abbrechen**, dem Schließknopf oder Escape bleibt alles bestehen.

Bei Änderungen am bestätigten Bestand prüfst du die Liste erneut. Ein noch
benötigter Eintrag, etwa eine Datei mit Lesemarkierungen, kann die gesamte
Aktion blockieren. Wähle dann die übrigen Dateien einzeln aus. Direkte
Freigaben gelöschter Einträge entfallen. Die Rechte an verbleibenden
übergeordneten Ordnern ändern sich dadurch nicht.

Der Server bereinigt ungenutzte Daten später. Andere Verweise auf dasselbe
Speicherobjekt können die Speicherfreigabe verhindern. Lokale Kopien und
Sicherungen werden durch diese Aktion nicht gelöscht.

### Was mit verbundenen Ordnern passiert

Ab Lumen Desktop 1.2.0-270 kann der Abgleich eine dauerhafte Löschung
im eigenen Konto bestätigen. Eine unveränderte Kopie verschiebt er nach
`.lumen-drive/history` im verbundenen Ordner. Lokal bearbeitete oder
verschobene Dateien bleiben erhalten. Andere Dateien werden weiter abgeglichen.

Öffne in Lumen Files **Synchronisierte Ordner → Mehr → Konflikte lösen**.
**Als neue Datei hochladen** erstellt eine neue Datei ohne die früheren
direkten Freigaben. Die Rechte des Zielordners gelten. **In Verlauf verschieben**
bewahrt die lokale Fassung im Verlauf. Bestätige nur die gewünschte Aktion
und starte den Abgleich. Bei zwischenzeitlichen Änderungen prüfst du erneut.

Gibt es das Ziel nicht mehr oder ist der Name belegt, sichere die lokale
Fassung vor einer Entscheidung. Verschiebe sie bei Bedarf bewusst an ein
gültiges Ziel mit freiem Namen. Ein entfernter Teilordner wird nicht
automatisch neu angelegt. Fehlt der verbundene Stammordner selbst, wähle
nach der Sicherung eine neue Verbindung.

### Wenn der Desktop-Abgleich anhält

Bei älteren Desktop-Versionen kann nach dem endgültigen Löschen der
Abgleich des betroffenen Ordners mit „Unvollständiger Drive-Bestand“
anhalten. Dann bleiben auch weitere Änderungen aus diesem Ordner aus.
Prüfe und sichere zuerst den lokalen Ordner samt Verlauf und noch nicht
übertragenen Änderungen. Aktualisiere zuerst Lumen Desktop und starte den Abgleich erneut.
Lass den alten Ordner stehen. Wenn der Abgleich weiter anhält und der
Serverordner noch besteht, kannst du die bisherige Zuordnung lösen
und ihn mit einem **neuen, leeren** lokalen Ordner verbinden.
Vergleiche anschließend beide Ordner und übernimm nur die Änderungen,
die du behalten möchtest. Das erneute Verbinden des gefüllten alten
Ordners kann gelöschte Dateien wieder hochladen.

## Bestehende Funktionen

Upload und Drag-and-drop, Suche, Liste/Raster, Mehrfachauswahl, Favoriten,
geschachtelte Ordner, Umbenennen und Verschieben, wiederherstellbarer Papierkorb,
Versionen und Eigenschaften bleiben erhalten. Reader und Lumen-Kontext prüfen
die Rechte an der konkreten Datei. Empfangene Quellen können persönliche
Lumen-Antworten speisen. Gespräche mit zusätzlichen Lesern erben diese Freigabe
nicht. Server-Verzeichnisse bleiben ein eigener Weg.

## Technische Kompatibilität

Es gibt keine globale Bereichsauswahl. Besitz und Rechte laufen über
`data_owner` und Projektmitgliedschaften. Neue Freigaben in `drive_shares`
erzeugen keine Mitgliedschaft.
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
