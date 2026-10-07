# Bestätigte Übergabe

Im privaten Arbeitsraum lassen sich eigenständige Gesprächsaufträge nach Abschluss,
Unterbrechung oder bestätigtem Anhalten an einen anderen Ausführungsort übergeben.
Die Webansicht zeigt Zielgerät, ausdrücklich bestätigten Zwischenstand und die
vorherigen Ergebnisdateien. Ein neuer Folgeauftrag besitzt weiterhin seine eigene ID.

Jede Übergabe erhöht die dauerhafte Generation. Claim, Lease und Abschluss sind
an Generation und Revision gebunden. Eine doppelte Übernahme startet keinen zweiten
Executor; ein verspäteter Worker kann keinen neuen Stand überschreiben. Nach vier
Übergaben ist ein neuer Auftrag erforderlich. Routinen und technische Berichte
werden nicht als freier Desktop-Auftrag umgedeutet.

Der Desktop pollt ausschließlich ausgehend. Vor der lokalen Ausführung erscheint
eine native Bestätigung; nur Auftrag, Zwischenstand und ausdrücklich angehängter
Kontext gehen an seine vorhandene Engine. Implizites Desktop-Gedächtnis, lokale
Dateien und Werkzeuge sind deaktiviert. Eine private Quittung wird vor dem Start
geschrieben. Der Desktop erneuert eine 60-Sekunden-Lease und hält spätestens nach
40 Sekunden ohne Bestätigung an. Unklare Abstürze werden nicht automatisch erneut
ausgeführt. Ein verlorener Ergebnis-Upload bleibt als Unterbrechung erkennbar.

Textausführung ist der qualifizierte Umfang. Allgemeine Desktop-Schreibaktionen,
Browsersteuerung oder Übertragung interner LLM-Sitzungen sind kein Bestandteil
dieser Freigabe. Dafür bleibt der separate Gerätefähigkeiten-Epic offen.

Prüfung: `pytest tests/test_handoffs.py`, nativer Qt-Test
`files/test_server_handoff.py`; Web-Ziel/Zwischenstand und 390/768/1440px im Browser.
Die Negativtests verwenden synthetische Modellantworten. Zusätzlich besteht
`tests/test_engine_live.py` mit wirklicher lokaler Inferenz auf Server und Desktop,
nativer Qt-Bestätigung, getrennten Ergebnissen und einem tatsächlichen
API-Prozessneustart vor dem Memory-Abgleich (siehe `verification.md`).

Die native Verbindung ist unter Einstellungen → Dateien & Speicher → Lumen Server
zugänglich. Drei Reiter zeigen eigene private Aufträge, den gemeldeten Backup-/
Prüf-/Restore-Stand und die zuletzt vom Desktop bestätigte Gedächtnisrevision.
Die Quittung wird nach dem lokalen SQLite-Commit gesendet, nicht schon beim Abruf.
Ein veralteter Stand nach einer Inhalts- oder Rechteänderung wird abgewiesen.
Der Server zeigt Zeitpunkt und Anzahl des bestätigten Abgleichs in der Geräteansicht.
