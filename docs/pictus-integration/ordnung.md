# Mehrfachauswahl, Duplikate und Rückblicke

09.10.2026: im Fotozweig implementiert, bisher nur isoliertes Testsystem.

- Mehrere Fotos (bis 100 je Aktion) einem Album hinzufügen/entfernen oder gemeinsam in den Papierkorb verschieben/wiederherstellen. Aktionen sind atomar und prüfen Dateirevisionen, Arbeitsraum und Zielordner. Papierkorb benötigt die Bestätigung der Auswahl. Bei Orts-/Ansichtswechsel wird die Mehrfachauswahl verworfen.
- Exakte Duplikate nach SHA-256 im eigenen Arbeitsraum, Vergleich mit Vorschauen/Originaldownloads. Auswahl erfolgt manuell, keine automatische Löschung. Ähnliche Fotos und Serien sind noch nicht abgedeckt.
- Jahresansicht, „An diesem Tag“ und „Ohne Aufnahmedatum“. Ausschließlich gültige numerische Aufnahmedaten aus Foto-Metadaten; kein Importdatum als erfundener Aufnahmetag. Der heutige Tag wird in der Browser-Zeitzone bestimmt. EXIF-Wandzeit wird nicht nachträglich als UTC ausgegeben. Ungültige/fehlende Daten erscheinen undatiert.

Prüfungen: 3 Organize-Tests und 1 Timeline-Test mit echten PostgreSQL-Abfragen. Fremdarbeitsraum, stale Revisionen, atomarer Namenskonflikt bei Restore, gelöschter Zielordner, Albumaktionen, UTC/Los-Angeles/Zurich-Jahresgrenze, ungültige Kalenderdaten und PostgreSQL-Sonderwerte geprüft. TypeScript/Web-Build erfolgreich. Statisches Review entdeckte und bestätigte Korrekturen an Sperrreihenfolge, Restore-Ziel, Ortswechsel und Nachlade-Navigation; Datumsformat vor PostgreSQL-Parsing zusätzlich eingeschränkt.

Echter Browserpfad im Testkonto: zwei synthetische Dateien gemeinsam in Papierkorb verschoben und wiederhergestellt; exaktes Bergsee-Duplikat verglichen; Rückblick/2023 aus ausdrücklich gesetztem synthetischem Aufnahmedatum geöffnet. Keine privaten Bilder verändert. Beleg: `lumen-fotos-demo-20261008/lumen-duplikate-test.jpg` im übergeordneten Arbeitsverzeichnis.
