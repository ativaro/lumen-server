# Drei Oberflächen für Lumen Server

05.10.2026 · Visuelle Konzepte mit erfundenen Beispieldaten, keine Screenshots
einer bereits implementierten Server-App. Beschriftungen und Geräteangaben in
Bildern sind illustrativ; sie versprechen insbesondere keinen
bereits vorhandenen Windows-/macOS-Desktop-Agenten.

## 1. Lumen Home — Empfehlung

Eine helle, ruhige Startseite. Links eine schmale Navigation, oben eine gemeinsame
Suche mit Gespräch, darunter die Apps. Laufende Aufträge und Sicherungen stehen
nebeneinander. Zuletzt verwendete Inhalte zeigen ihre Herkunft.

Für den Alltag am einfachsten: sofort eine App öffnen, einen Auftrag weiterführen
oder nach etwas fragen. Technische Details erscheinen erst bei Bedarf.

![Lumen Home](01-lumen-home.png)

## 2. Lumen Control

Dunkles Petrol, Mint, horizontale Navigation. Apps links, laufende Aufträge als
Zeitleiste in der Mitte, Sicherungen und Serverzustand rechts. Mehr Überblick
über dauerhaft laufende Arbeit, etwas dichter als Home.

Geeignet, wenn Lumen Server häufig mehrere Abläufe parallel betreut. Charts
erscheinen nur mit echten Messdaten; Fortschrittsprozente nur, wenn messbar.

![Lumen Control](02-lumen-control.png)

## 3. Lumen Workspace

Der Arbeitsinhalt steht im Mittelpunkt. Eine schmale App-Leiste, Arbeitsräume als
Tabs, Dateien/Notizen/Aufgaben in der Mitte und Lumen im aufklappbaren Seitenbereich.
Der Assistent kennt den ausdrücklich geöffneten Kontext. Ergebnisse werden als
Dokument, Tabelle oder Vorschau dargestellt.

Am stärksten für längere Arbeit an Projekten. Als einzige Startseite weniger
übersichtlich für Sicherungen und Serverwartung, als App-Arbeitsbereich sehr gut.

![Lumen Workspace](03-lumen-workspace.png)

## Gemeinsame Regeln für die Umsetzung

- Empfehlung: **Home als Startseite und Workspace innerhalb der Apps**.
- Mehrbenutzerfähig von Anfang an: Konto und aktiver Bereich („Privat“ oder
  Arbeitsraumname) sichtbar; persönliche Startseite zeigt nur erlaubte Inhalte.
  „Personen“ und Serververwaltung erscheinen nur für die passende Rolle.
  Einladungen, Mitgliederrechte und geteiltes Gedächtnis sind klare eigene Ansichten.
- Unter „Aufträge“ liegt der Bereich „Routinen“: Ziel, aktiv/pausiert, Auslöser,
  nächster Lauf, letzter Befund und zuständige Person. Anlegen bietet „Regelmäßig
  prüfen“, „Zu einer Zeit“ oder „Bei einem Ereignis“ mit verständlicher Vorschau.
  Auf der Startseite erscheinen relevante Funde, nicht jeder stille Prüflauf.
- Alle drei Informationsarchitekturen können helle und dunkle Lumen-Themes haben.
  Die Wahl betrifft Navigation und Gewichtung, nicht bloß eine Farbpalette.
- Erst bestehende Desktop-Tokens und Komponentenregeln abgleichen; neue Web-Tokens
  ergänzen, statt die Desktop-Themes unbeabsichtigt zu ändern.
- Eine gemeinsame Suche mit Gespräch. Enter sendet, Shift+Enter erzeugt eine Zeile.
- Mikrofon hat eine eigene freie Klickfläche, Tooltip blockiert keine Bedienung.
- Einheitliche Typografie, Abstände, Icongrößen, Buttons und statusabhängige Aktionen.
- Tabellen, Vorschauen und Regler sind echte zugängliche Komponenten mit klaren
  Zuständen. Generierter Inhalt wird nicht als ausführbares HTML übernommen.
- „Server“, „NAS“ und Gerätenamen kennzeichnen Herkunft und Ausführungsort.
- Gekoppelte Desktop-Geräte erscheinen unter „Geräte“. Jeder Auftrag zeigt seinen
  tatsächlichen Ausführungsort. Kontextaktionen „Auf Server weiterführen“ und
  „Auf diesem PC fortsetzen“ nutzen die MCP-/Übergabedienste. Übertragene Dateien
  werden als Verknüpfung oder Kopie kenntlich gemacht; Offline-Zustände bleiben sichtbar.
- Verbindungen zeigen drei verständliche Bereiche: „Aufträge“, „Sicherungen“ und
  „Geteiltes Gedächtnis“. Neue Erinnerungen erscheinen mit Herkunft und bei Bedarf
  „Übernehmen“; technische Ereignis-IDs bleiben aus der normalen Oberfläche heraus.
- Status wie „Gesichert“ und „Wiederherstellung geprüft“ bleiben unterscheidbar.
- Auf Smartphone: Navigation unten, Aufträge/Sicherungen untereinander;
  der Assistent öffnet als eigene Ansicht statt als gequetschte dritte Spalte.
- Bei einem gesperrten Tresor keine sensiblen Titel, Einträge oder Suchtreffer.
- Maximal fünf letzte Gespräche, anschließend „Mehr laden“; erledigte und
  abgebrochene Aufgaben lassen sich aus der Übersicht schließen.
- Vor Freigabe Browser-Screenshots mit dem gewählten Entwurf vergleichen:
  Größen, Typografie, Leerraum und Ausrichtung, nicht nur Funktionsfähigkeit.
