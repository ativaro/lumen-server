# Diensteprüfung im Seitenpanel

Unter Geräte → Dienste prüfen öffnet sich das freigegebene Prüfpanel (Entwurf 2)
rechts neben dem Gerät. Auf schmalen Bildschirmen steht es über den Gerätedetails.
Es zeigt tatsächliche Einzelprüfungen von Serververbindung, Lumen-Wächter und
Auftragsdienst. Übersicht und Verlauf können gespeicherte Prüfungen wieder öffnen.
Schließen beendet keine bereits gestartete Prüfung.

Connector 1.5 fragt ausschließlich systemctl --user show für diese drei festen
Dienste ab. Es werden keine Dienste gestartet oder geändert. Vor der Prüfung und
jeder Zwischenmeldung werden die aktuellen Rechte geprüft. Zwischenmeldungen
laufen über /bridge/actions/{id}/progress, mit bestehender Geräte-/Kontenbindung,
Revision und Ablaufzeit. Bereits gemeldete Ergebnisse bleiben unveränderlich;
ein erfolgreicher Abschluss muss mit allen drei Einzelmeldungen übereinstimmen.
Migration 052_service_progress.sql ergänzt die begrenzte Fortschrittsspalte.

Aktiv bedeutet in Ordnung; fehlgeschlagen oder unerwartet gestoppt bedeutet
Problem. Inaktiv mit ausgeschaltetem Autostart ist zulässig. Fehlende Dienste,
Zeitüberschreitungen und unbekannte Zustände werden separat angezeigt. Alte
Clients liefern weiterhin Abschlusswerte, aber keine künstlichen Zwischenstände;
inaktiv ohne bekannte Startvorgabe gilt als unklar.

Prüfungen am 06.10.2026:
- 147 bestanden/6 übersprungen im isolierten Stand aus cb5d287 plus diesen Änderungen.
- Browser: echte Fixture-Zustandsfolge 0/1/2/3, Problem/absichtlich inaktiv,
  Unterbrechung, alte Ergebnisse, Schließen/Wiederöffnen, DE/EN und 390/768/1440 px.
- Native HTTPS-Prüfung: Server speichert 0/1/2/3 Ergebnisse, anschließender Abschluss,
  Berechtigungsentzug und native Opt-out-Einstellung bestanden.
- Produktionsbuild, Ruff und installierte Connector-Kopien geprüft.

Die Gesamtprüfung im gemeinsam bearbeiteten Arbeitsverzeichnis traf parallel
geänderte Wissen-/Datei-Migrationen und schlug fehl (58 Fehler). Deshalb erfolgten
abschließende Tests und Installation aus einem separaten Quellstand und einer
separaten Testdatenbank. Diese fremden Änderungen wurden nicht mit veröffentlicht.

## Diensteprüfung (Connector 1.5.1)

Das Seitenpanel meldet jeden der drei Prüfschritte einzeln. Ein erfolgreicher
`oneshot`-Dienst darf nach seiner Ausführung inaktiv sein: „In Ordnung – bereit,
läuft nur bei Bedarf“. Ein fehlgeschlagener letzter Lauf bleibt ein Problem.
Nicht auslesbare Zustände bleiben unklar. Diese Prüfung liest nur systemd-Status
und startet keine Dienste. Bereits gespeicherte Ergebnisse werden nicht
umgedeutet; nach einem Connector-Update bitte „Erneut prüfen“ verwenden.

Nachprüfung 1.5.1: 149 Tests bestanden/6 übersprungen auf isoliertem Stand
a17331f plus Korrektur, Browserprüfung und tatsächliche lokale Dienste bestanden.
Erfolgloser oneshot-Lauf bleibt als Fehler abgedeckt.

## Fortschritt für alle Geräteaktionen

Auch Updates prüfen/installieren, Dienste neu starten, Systemstatus, Wake-on-LAN
und App-/Dateiübergaben besitzen ein Aktionspanel. Direkte Geräteaktionen öffnen
es beim Start; Übersicht, Aktivitäten und Verlauf öffnen dieselbe Quittung erneut.
Gemeinsame Diagnose und Verwaltung bieten das Panel pro Zielgerät an. Automatische
Statusabfragen öffnen keine Oberfläche ungefragt.

Der Ring zählt bestätigte Schritte: Serverannahme, Übernahme am Desktop,
empfangenes Ergebnis. `claimed` zeigt die laufende Aktion, aber keinen erfundenen
Installationsprozentsatz. Fehler, Ablehnung und Ablauf bleiben sichtbar; unbekannte
Ausführungsfolgen werden nicht als erfolgreich dargestellt. Dienste behalten ihre
einzeln gemeldeten Prüfschritte. Die vorhandenen Quittungen und Berechtigungen
bleiben maßgeblich, keine neue API oder Migration ist erforderlich.

Ergebnisse zeigen Messwerte, Dienstzustände bzw. die geprüfte/installierte Revision.
Wake-on-LAN bestätigt zunächst nur das gesendete Signal. Erst ein frischer Kontakt
des Zielgeräts nach dem Auftrag zeigt „Gerät wieder verbunden“. Nur lesende Abfragen
haben im Panel „Erneut prüfen“; Änderungen nutzen weiterhin den regulären Aktionsweg.
Schließen bricht keinen Auftrag ab und Wiederöffnen startet keinen neuen.
