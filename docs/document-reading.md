# Quellen mit Lumen lesen

Lumen liest zugängliche Drive-Dateien über `lumen_files_read` und Quellen im
Projektgespräch über `lumen_project_source_read`. Bereits zugängliche Dateien
müssen nicht nochmals angehängt werden. Projektgespräche bleiben auf die aktuell
zulässigen Projektquellen begrenzt; Verknüpfungen erteilen keine Dateirechte.

Unterstützt sind PDF, DOCX/DOCM, XLSX/XLSM, PPTX/PPTM, ODT/ODS/ODP,
UTF-8-Text/Markdown/CSV/JSON und Rasterbilder einschließlich JPEG/PNG und der
vorhandenen HEIF/JXL-Konvertierung. Alte binäre DOC/XLS/PPT-Dateien benötigen
einen zusätzlichen isolierten Konverter, der nicht Teil dieses Lesers ist.

PDFium liest PDF-Text und stellt Seiten dar. Bei fehlender oder unbrauchbarer
Textebene wird Tesseract lokal mit Deutsch/Englisch verwendet. Word-Tabellen,
Kopf-/Fußbereiche, gespeicherte Excelwerte und Formeln sowie eingebetteter
Bildtext werden gelesen. Makros und externe Verknüpfungen werden nicht ausgeführt;
Formelergebnisse werden nicht neu berechnet. OCR kann Zeichen verwechseln.

Jeder Abschnitt enthält `text`, `blocks` mit Methode/Position, `coverage` und
`next_offset`. Für vollständige Antworten bis `next_offset=null` weiterlesen,
jeweils mit derselben Revision. Lange Notizen und frühere Gesprächsbeiträge
lassen sich ebenfalls abschnittsweise lesen. Ein veränderter oder entzogener
Stand wird abgelehnt. Frühere KI-Antworten bleiben als solche gekennzeichnet.

Mit `page=1` bzw. einer anderen PDF-Seite, `offset=0` und derselben Revision
liefern die bestehenden Werkzeuge zusätzlich einen echten MCP-Bildblock.
Rasterbilder haben Seite 1. Das konfigurierte Modell muss Bilder annehmen können.
Der Dokumenten-Skill erläutert Qualitätsprüfung, Belege und Fehlerdiagnosen.
Es wird dafür kein neuer Cloud-Dienst eingerichtet.

Gelesene Abschnitte liegen in einem flüchtigen, auf 32 MiB und 128 Einträge
begrenzten RAM-Cache. Der Schlüssel bindet Eigentümer, Datei, Version und
Inhaltshash. Rechte und Version werden auch bei Cachetreffern erneut geprüft.
PDF-Fortsetzungen beginnen bei der passenden Seite; OCR liefert nach längerer
Verarbeitung eine fortsetzbare Portion. Ein Neustart verwirft den Cache.
Es gibt dafür keine neue Datenbanktabelle oder dauerhaft wachsende Ablage.

Parser laufen ohne Netzwerk und Dienstschlüssel in der bestehenden
Landlock-/Seccomp-Grenze. Höchstens zwei Parser arbeiten je API-Prozess gleichzeitig.
Pro Aufruf sind Ausgabe, Arbeitsspeicher, CPU und Laufzeit begrenzt. Ressourcen-
oder Parserfehler sind keine Behauptung, dass eine Datei beschädigt sei.
Bei fehlender Isolation wird kein ungeschützter Ersatzprozess gestartet.

Originaldateien werden nicht verändert. Der Reader erzeugt dadurch keine neue
durchsuchbare PDF-Datei und keine layoutgetreue Übersetzung. Der Browser-Reader
behält seine eigenen Anzeigegrenzen; dieser Vertrag beschreibt die KI-Werkzeuge.

### Bildvorschau und Bildverständnis

Die Drive-Vorschau zeigt HEIC/HEIF und weitere Rasterformate über denselben geschützten Decoder wie das Quellenwerkzeug. Eine fehlende OCR-Textebene verhindert die Bildansicht nicht. Das Original bleibt unverändert.

Unter Einstellungen → KI und Modelle → Bildverständnis lassen sich Anbieter, Zugang und Bildmodell unabhängig vom Gesprächsmodell prüfen und speichern. Der normale OpenCode-Provideradapter übernimmt die Bildanfrage; eine eigene OpenAI-kompatible Adresse (`https://`, im eigenen Netz auch `http://`) muss wie bei der Gesprächsanbindung von der Serververwaltung freigegeben sein. Auf Wunsch wird der aktuelle Gesprächszugang ausdrücklich als eigener Bildzugang übernommen. Spätere Änderungen des Gesprächszugangs ändern diesen Bildzugang nicht. Leere Schlüsselfelder behalten ausschließlich den gespeicherten Schlüssel derselben Anbieter-/Adresskombination. Die Schlüssel bleiben in der bestehenden verschlüsselten Konfiguration und werden nicht an die Oberfläche zurückgegeben.

Die Prüfung nutzt ausschließlich ein künstliches Testbild. Erst ein aufgerufenes Bildwerkzeug überträgt eine begrenzte JPEG-Seitenansicht an den gewählten Bildanbieter. Das Gesprächsmodell bleibt aktiv; lokale OCR benötigt keinen Bildanbieter. Das Ergebnis ist als abgeleitete Analyse gekennzeichnet; Originalquelle, Version und Rechte werden vor und nach der Auswertung geprüft. Eine Änderung/Widerruf des Bildzugangs während der Anfrage verhindert die Ausgabe. In Projektgesprächen gilt derselbe Weg ausschließlich für Projektquellen. Die kurzlebige Bildsitzung hat keine Werkzeuge oder MCP-Zugänge und wird anschließend gelöscht.

Bestehende gespeicherte `vision_model`-Auswahlen werden ausschließlich in `vision.image_config` als eigener Bildzugang gelesen und bei der nächsten bewussten Anbindungsänderung im neuen Feld gespeichert. Keine Schema- oder Bestandsmigration, keine Änderung persönlicher Modellauswahlen. Der Eintrag kann unabhängig ausgeschaltet werden. Protokoll: [OpenCode Messages](https://opencode.ai/docs/server/#messages), [Provideradapter](https://opencode.ai/docs/providers/).
