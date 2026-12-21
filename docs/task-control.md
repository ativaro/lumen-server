# Aufträge steuern

Aufträge zeigt laufende und frühere Ausführungen aus Gesprächen, Projekten und
Automationen. Status, Herkunft, Ziel, letzter Fortschritt, Ergebnis und Fehler
gehören zur Ausführung. Starten erzeugt einen Auftrag; Stoppen beendet diesen
Durchlauf. Erneutes Ausführen erzeugt eine neue ID und erhält den alten Verlauf.
Ein laufender Auftrag wird vor einem Neustart gestoppt.

Gesprächsneustarts behalten den bisherigen Gesprächskontext als feste Kopie.
Quellenverknüpfungen und Dienstfreigaben werden erneut geprüft; ausdrücklich
angehängte Kopien bleiben erhalten. Projektneustarts verwenden die aktuelle
Projektfassung einschließlich Abhängigkeiten. Automationen können einmalig erneut
laufen, ohne ihren Zeitplan zu aktivieren oder zu verschieben. Deaktivieren einer
Automation beendet ihre laufenden Aufträge und verhindert weitere automatische
Starts. Bereits ausgeführte externe Schritte werden durch Stoppen nicht zurückgenommen.

Leser können beobachten. Erneute Ausführung persönlicher Aufträge verwendet nur
das eigene Konto; Projektaufgaben benötigen Projekt- und Originalrechte; eine Projektmitgliedschaft
erteilt keine pauschale Freigabe verknüpfter privater Inhalte.
Doppelte Startanfragen mit derselben ID erzeugen genau einen neuen Durchlauf.

## Prüfung am 6. Oktober 2026

175 Backendprüfungen nach Integration der Persona- und Files-Änderungen bestanden, 9 umgebungsabhängige Prüfungen übersprungen.
Web-Build mit TypeScript erfolgreich. Browser mit separater PostgreSQL-Datenbank:
Neuer Auftrag, Stop während echter Worker-Ausführung, erhaltenes Teilergebnis,
Neustart mit neuer ID und Rücksprung zum alten Ergebnis, Fehler erneut versuchen,
einmalige deaktivierte Automation, Automation deaktivieren und laufenden Durchlauf
stoppen, Leserechte, Such-/Status-/Herkunftsfilter und Deutsch/Englisch geprüft.
Ansichten mit 320, 768, 1024 und 1440 Pixeln ohne horizontalen Überlauf.
Der Modellaufruf war für den Stop-Test kontrolliert ersetzt; Ausführung und
Abbruchschutz liefen durch den echten Worker.

## Historischer installierter Stand vom 06.10.2026

Am 6. Oktober 2026 lokal als `task-control-d79ffb7` für API, Worker und Web
installiert; Quellstand in `main` integriert. PostgreSQL-Dump und vorherige
Container-Images liegen unter `.runtime/task-control-before.*`. Die damalige Migration ergänzte Felder. Die damaligen Rückwegbelege liegen unter
`.runtime/task-control-release-d79ffb7/rollback-images.json`; sie sind kein
Rücksetzverfahren für heutige Datenbanken. Für einen aktuellen Rückweg gelten
[Serversicherung und Wiederherstellung](server-recovery.md).

Über HTTPS mit geprüftem Serverzertifikat: Auftrag über die echte Warteschlange
abgeschlossen, neuer Durchlauf mit neuer ID und unverändertem Vorresultat,
Ergebnisdatei HTTP 200, Ereignisverlauf und aktiver Worker geprüft. Im installierten
Browser zusätzlich erneut ausgeführt, gestoppt und das frühere Ergebnis geöffnet;
keine Browser-Ausnahme. Temporäres Konto, Arbeitsraum, Aufträge, Queue-Einträge
und Ergebnisdateien danach entfernt. Installierte Python-Dateien sowie ausgelieferte
JavaScript-/CSS-Dateien gegen das Release abgeglichen.
