# Lumen Projekte und Aufgaben

Ein Projekt fasst Quellen, Gespräche, Analysen und Aufgaben zusammen. Originale
behalten ihre eigenen Zugriffsrechte; eine Projektmitgliedschaft gibt keine
privaten Dateien, Gespräche oder Code-Werkzeuge frei.

Im Tab **Aufgaben** genügt ein Titel. Einträge lassen sich abhaken, mit einer
mehrzeiligen Notiz und einem optionalen Fälligkeitsdatum ergänzen sowie in einen
wiederherstellbaren Papierkorb verschieben. Die Desktop-Server-App verwendet
dieselbe Oberfläche. Auf schmalen Bildschirmen öffnet die Liste eine eigene
Detailansicht mit **Zur Liste**.

**Erinnerungen** gelten persönlich. Der Zeitpunkt erzeugt eine Meldung in Lumen
Notification; Handyhinweise sind je Erinnerung optional und verwenden die
bestehenden Zustellungseinstellungen und die Ruhezeit. Lesen der Meldung erledigt
keine Aufgabe. Abhaken oder Archivieren beendet die Erinnerung; Wiederöffnen
reaktiviert sie nicht automatisch. Bei verlorenem Projektzugriff werden neue
Titel und Inhalte nicht an ehemalige Mitglieder weitergegeben.

**Code-Aktionen** sind optional: ein vorhandenes Werkzeug oder eine Automation
in Lumen Code auswählen, die Vorschau prüfen und ausdrücklich starten. Die
Verknüpfung startet nichts. Aufgabentext und Projektbezug dienen als Eingabe;
die Code-Aktion behält ihre eigenen Quellen, Freigaben, Revisionen und
Ausführungsbestätigungen. Ergebnis und Durchlaufstatus sind im Projekt sichtbar.
Ein abgeschlossener Durchlauf verändert das menschliche Häkchen nicht.

## Gemeinsamer Daten- und Werkzeugweg

- `/api/project-collections/{project_id}/tasks` verwendet vorhandene manuelle
  `project_items`; es gibt keine zweite Aufgabenhaltung. Schreiben verlangt
  aktuelle Revision und Projektbearbeitungsrecht.
- Migration148 ergänzt Code-Verweise sowie persönliche Erinnerungs- und
  Durchlaufzuordnungen. RLS schützt diese Zuordnungen pro Person und aktuellem
  Projektrecht. Gespeicherte Originale werden weder verschoben noch konvertiert.
- Code startet über die bestehenden Transaktionen aus `code_library` und
  `code_block_runs`. Desktop-Verbindungen müssen Projekte **und** Code freigeben;
  eine entzogene Code-Freigabe blockiert keine gewöhnlichen Text-/Häkchenänderungen.
- Native Lumen-Werkzeuge `lumen_project_task_*`, passende gepaarte MCP-Werkzeuge
  und die eingebaute Fähigkeit `lumen-project-tasks` nutzen denselben API-Kern.
  Im quellgebundenen Projektgespräch sind nur die passenden Lesewerkzeuge erlaubt.
- `/api/projects/{project_id}/items` trägt Vorhaben und Aufgaben. Ein Eintrag führt
  nichts aus und wiederholt sich nicht; was regelmäßig laufen soll, ist eine
  gewöhnliche Routine mit Auftragstext. Das Projektmodell führt keine
  Arbeitsräume ein.

## Prüfungen

`tests/test_project_checklist.py` prüft echte PostgreSQL-Speicherung, konkurrierende
Revisionen, Leser/Fremdkonten, Desktop-App-Berechtigungen, Erinnerungslebenszyklus,
Widerruf und vorhandene Code-Ausführung ohne automatische Erledigung.
`web/tests/project-checklist.browser.js` prüft die reale Oberfläche mit
synthetischen API-Antworten: Text/Leerzeilen, bewusster Start, Konflikterhalt,
Papierkorb, vier Themes und Breiten320–1440. Vor Installation folgt ein eigener
Staging-Durchlauf mit gewöhnlichen synthetischen Konten. Quellprüfung allein
bestätigt weder APNs-Zustellung auf einem echten iPhone noch native Mobile-UI.
