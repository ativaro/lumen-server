# Lumen Projektjournal

Das Journal verbindet Projektstand, Verlauf, Aufgaben, Quellen und Gespräche.
Die Desktop-Projekt-App öffnet heute dieselbe Serveroberfläche; es gibt keinen
zweiten nativen Projekteditor und keine automatische lokale Projektreplik.

Projekte verknüpfen Originale, verschieben sie nicht und erteilen keine zusätzlichen
Leserechte. Drive, Notes, Photos und Gespräche behalten ihre Eigentümer und
Freigaben. Es gibt keine globale Projektwahl, siehe [Ressourcenvertrag](account-resources.md).

## Fragen im Projekt

Der aktuelle Journal-Composer beginnt ein gebundenes [Projektgespräch](project-conversations.md).
Seine Quellen werden im Projekt verwaltet; der Chat verlangt nicht vor jedem
Beitrag erneut die alte manuelle Quellenauswahl. Zulässige Werkzeuge lesen nur
dieses Projekt und dessen freigegebene gespeicherte Quellen. PDF-, Office- und
Textinhalte verwenden den [begrenzten Dokumentleser](large-sources.md); ein
Bild-/Videoverweis ist keine Zusage vollständiger inhaltlicher Interpretation.
Ressourcenrechte, KI-Einwilligung, Gerätefreigaben und aktuelle Fassungen gelten
vor jedem Zugriff und vor der Wiederverwendung früherer Quellantworten.

Antworten bleiben persönliche Gesprächsinhalte. Ein berechtigter Schreibzugriff
kann den Verweis dem Projekt hinzufügen, ohne private Gesprächsinhalte für alle
Mitglieder freizugeben. Aufgaben und Code-Aktionen folgen ihrem eigenen
[aktuellen Vertrag](projects.md); ein Quellenlink startet keine Ausführung.

## Historische Journal-/Kartenabnahmen vom 13.–15.10.2026

Die folgenden nativen Migrations- und Bildbelege beschreiben den damaligen Stand;
sie belegen keine heutige automatische Übernahme lokaler Projektdaten.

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
