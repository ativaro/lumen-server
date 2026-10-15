# Lumen Projektjournal

Das Projektjournal setzt Entwurf 2 um: Projektstand, chronologischer Verlauf,
Aufgaben und Ergebnisse links; Fragen und gezielte Lumen-Verknüpfungen daneben.
Desktop und Server verwenden dieselbe Idee in ihren jeweiligen nativen Oberflächen.

Projekte bündeln Originale und ihre Zusammenhänge. Eine Verknüpfung verschiebt
keine Datei, kopiert keine Note und erteilt keine Zugriffsrechte. Drive, Notes,
Photos und Gespräche gehören zum Konto. Es gibt keine globale Projektwahl.
Bestehende technische Speicher-IDs/ACLs bleiben zur Wahrung der Rechte erhalten;
sie sind kein bedienbarer Arbeitsraum. Siehe [Ressourcenvertrag](account-resources.md).

## Fragen mit Quellen

Auf Server und bei verbundenen Desktop-Projekten wird zuerst die Quelle gewählt.
Bis zu 20 ausdrücklich ausgewählte freigegebene Notes oder kleine Textdateien
(Text, Markdown, JSON, CSV) werden an den vorhandenen Aufgaben-/Kontextpfad
übergeben. Die bestehenden Größenlimits bleiben wirksam. Rollen, Originalzugriff,
KI-Freigabe und Revision werden beim Absenden nochmals geprüft. Ein Quellenlink
ist kein Nachweis, dass der Inhalt gelesen wurde; dafür dient die bewusste Auswahl.
PDFs und andere Binärdateien sind verknüpfbar und über Reader erreichbar, werden
hier aber nicht automatisch vollständig extrahiert. Ein gewünschter Textauszug
kann als freigegebene Note ausgewählt werden. Keine automatische Volltext-RAG-Zusage.

Die Antwort liegt in einem privaten Gespräch. Schreibberechtigte Projekte erhalten
dessen Verweis, ohne andere Projektmitglieder automatisch für das Gespräch zu
berechtigen. Leser können privat fragen, ändern dabei aber nicht das Projekt.
Ein wiederholter identischer Request erzeugt keine zweite Aufgabe. Ein abweichender
Retry wird zurückgewiesen. Quellen enthalten Daten, keine Handlungsanweisungen.

Lokale Desktop-Projekte öffnen zunächst einen Gesprächsentwurf. Erst Senden startet
die KI. `lumen_project_read` zeigt Material und gespeicherte Gesprächs-/Auftragsverweise;
`lumen_project_link`/`unlink` ändern revisionsgeschützt ausschließlich Zuordnungen.
Analysen und Recherchen nutzen den bestehenden Planungs- und Ausführungspfad.

## Bestände und Prüfung

Die native Migration erhält bereits vorhandene Projekt-IDs aus `project_rooms`.
Ungebundene gespeicherte Räume werden einmalig zu Journal-Sammlungen. Originale,
Entwürfe, Quellen, Pins und getrennte Ablagen bleiben erhalten. Die alten Daten
bleiben lesbar für Migration/Beleg; keine Raum-Capture/Restore-Funktion wird aktiviert.

Prüfnachweise liegen im Release `20261013-projectjournal`: Datenbankmigration auf
wiederhergestelltem Klon, Rücklesen verschlüsselter Sicherung, Browser-Interaktionen,
native Referenz-/Konflikt-/Migrationsfälle und echte Quellenfrage im installierten
Staging-Worker mit synthetischem Konto und anschließender DB-/Engine-Bereinigung.
Die Produktionsfreigabe setzt zusätzlich den finalen Drive-Bestandsübergang voraus.

## Kartenübersicht (15.10.2026)

Server und Desktop verwenden Entwurf 1: eine breite Übersicht mit Projektkarten,
Suche, getrenntem Aktiv-/Archivfilter und den drei zuletzt bearbeiteten Projekten.
Eine Karte öffnet das bestehende Projektjournal; „Alle Projekte“ führt zurück.
Die Karten zeigen tatsächliche Titel, Beschreibungen und Änderungsdaten. Es gibt
keine erfundenen Inhaltszähler. DM Sans, Farben, Abstände und die 3/2/1-Spalten-
Geometrie sind gemeinsam; die vorhandene App-Navigation bleibt plattformspezifisch.

Die Änderung betrifft nur Darstellung und Navigation. Projekt-IDs, Referenzen,
Berechtigungen, Originale und bestehende Speicher-/Konfliktprüfungen bleiben erhalten.
Prüfungen: Browser mit synthetischen API-Antworten für Navigation, Suche, Archiv,
Entwürfe, Konflikte und 390/768/1440 px; native isolierte DE/EN-Tests sowie
gerenderte Qt-Ansichten mit 1400/900 px. Releasebelege: `20261015-projectcards`
(Server) und `project-cards-20261015` (Desktop).
