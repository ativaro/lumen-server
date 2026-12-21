# Lumen Notes: direkt formatieren

Die Serveroberfläche bearbeitet den formatierten Notiztext direkt. Text markieren und Fett, Kursiv oder Unterstrichen wählen; Überschriften, Listen, Aufgaben, Zitate und Tabellen sind direkt bearbeitbar. Links werden über ein beschriftetes Eingabefeld bearbeitet. Rückgängig/Wiederholen und die Tastenkürzel bleiben innerhalb einer Notiz erhalten. Die normale Ansicht enthält keinen Markdown-Quelltext und keinen Vorschau-Umschalter.

Der bestehende Speichern-Knopf bleibt verbindlich; dies führt keine automatische Speicherung ein. Versionsprüfung, Konfliktfehler, Schreibrechte, Tags, Export und Geräteabgleich benutzen unverändert denselben Notiztext. YAML-Metadaten sind ausgeblendet; eine Tagänderung erhält Cursor und Text-Undo. Ein neu geladener fremder Text setzt die lokale Undo-Historie zurück. Speichern oder ein abgelehnter Schreibversuch setzt sie nicht zurück.

Tiptap/ProseMirror verwaltet Eingabe, Auswahl und Undo. Markdown bleibt das Speicherformat. Unveränderte Blöcke behalten ihre ursprüngliche Schreibweise. Ein Strukturvergleich vor der Freigabe zum Bearbeiten schützt unbekannte Syntax: Bilder/Einbettungen, HTML außer Unterstreichungen, Fußnoten, Referenzdefinitionen, Kommentare und Block-IDs bleiben als atomare Inhaltsblöcke erhalten. Diese Sonderblöcke lassen sich als Ganzes auswählen/entfernen, ihr Inneres wird im Web noch nicht bearbeitet. Wiki-Verknüpfungen zeigen ihr Label und behalten ihr ursprüngliches Ziel. Bilder werden nicht automatisch aus fremden URLs nachgeladen. Unterstreichungen verwenden wie Desktop `<u>…</u>`.

Kein neues Arbeitsraumkonzept, keine API-, Rechte- oder Datenbankschemaänderung. Die gemeinsame Editor-Komponente wird auch in der bestehenden Gedächtnisansicht verwendet.

## Abnahme

`web/tests/note-rich-document.ts`: 82 Browser-Codec-Prüfungen (unveränderte Bytes, isolierte Absatzänderung, CRLF/Metadaten, Tabellen, Aufgaben, gemischte Links, Unterstreichen und geschützte Importinhalte).

`scripts/check_note_editor_browser.cjs`: isolierte Komponentenprüfung über Playwright CLI, StrictMode, Formatieren, Aufgaben, Tabellen, Undo/Redo, Tags, Wiederöffnen, Schreibschutz, Deutsch/Englisch, 320/768/1024/1440 Pixel.

`scripts/check_notes_rich_page.cjs`: vollständige Notes-Seite mit synthetischem Konto und vollständig abgefangenen API-Anfragen; Speichern mit Revision, Konflikt ohne Entwurfsverlust, Tags, Wechsel und Abbruch, responsive Darstellung. Kann mit identischen geprüften Assets gegen Staging/Produktion laufen, ohne echte Kontodaten zu lesen oder zu schreiben.

Beide Skripte erwarten `LUMEN_PLAYWRIGHT_CLI` und `LUMEN_BROWSER_TEST_URL`; der Browser verwendet ausschließlich ein isoliertes Testprofil. Der Regressionstest wartet nach Strg+Ende auf die browserseitige Auswahlübernahme, bevor die nächste Taste gesendet wird; anschließend wird die tatsächliche Einfügestelle überprüft. Auch die Notizliste zeigt eine bereinigte Textvorschau ohne YAML-Header oder Markdown-Zeichen.

## Ruhige Seite, offene Punkte, Mit Lumen besprechen (20.11.2026)

Nach dem freigegebenen Klick-Entwurf: Suchfeld, Listenkopf, Umschalter, Editor-Kopf, Fußzeile und Listenzeilen haben feste Höhen. Ein Klick auf eine Sammlung wechselt nur den Inhalt der Liste; die bisherige Liste bleibt stehen, bis die neue da ist, und die offene Notiz samt ungespeichertem Entwurf bleibt offen (keine Rückfrage beim Sammlungswechsel). Jede Sammlung zeigt ihre Anzahl. Der Lumen-Zugriff der Sammlung ist ein Schild im Listenkopf, der KI-Zugriff der Notiz ein Schild im Editor-Kopf; Umbenennen/Entfernen einer Sammlung, Verschieben der Notiz, Export und Entfernen liegen in Menüs (gemeinsamer Baustein `web/src/menu.tsx`, auch von Drive benutzt). „Neu“ hat ein Menü für Tagesnotiz und Vorlage; die Tagesnotiz wechselt die gewählte Sammlung nicht.

**Offene Punkte:** `rust/src/note_checklist.rs` liest die Checklisten-Punkte einer Notiz (`- [ ]` mit Text; leere Kästchen, Codeblöcke und YAML-Kopf zählen nicht). Listen- und Einzelantworten für Notizen tragen `checklist: {done,total,open:[{line,text}]}`; daraus stammen der Zähler „x von y erledigt“ und die Ansicht „Offene Punkte“. `POST /api/notes/{id}/checklist` mit `{revision,line,done}` hakt genau eine Zeile ab, mit den Schreibrechten und dem Revisionsschutz des normalen Speicherns (409 bei veraltetem Stand oder einer Zeile ohne Punkt). Keine KI, kein Schema.

**Mit Lumen besprechen:** Ein Blatt über dem Editor legt einen normalen Auftrag an (`POST /api/tasks`, die Notiz als Verweis in ihrer gespeicherten Revision) und zeigt Arbeitsschritte und die vorhandene Vorschlags-Ansicht (`web/src/proposals.tsx`) samt Übernehmen, Ablehnen und Zurücknehmen. Die vorformulierten Bitten sind nur Texte für das Modell. Ohne KI-Zugriff der Notiz gibt es einen Hinweis mit Knopf zum Erlauben; ungespeicherte Änderungen müssen zuerst gespeichert werden. Hat der Nutzer für die Sammlung „Notizänderungen automatisch übernehmen“ gewählt, kann ein Vorschlag wie bisher nach dieser Regel übernommen werden; die Bitte fordert ausdrücklich eine Vorschau an.

`web/tests/notes-design.browser.js`: Playwright-Rückruf mit abgefangenen API-Anfragen; misst, dass Lage und Größe von Spalten, Kopfzeilen und Fußzeile beim Klick durch die Sammlungen gleich bleiben, und prüft Zähler, Menüs, offene Punkte, das Blatt und schmale Ansichten. `tests/test_rust_note_checklist.py`: Auswertung, Abhaken, Revision und Rechte gegen das Rust-Backend.
