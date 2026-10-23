# Mehrere persönliche Desktops prüfen

Unter **Geräte → Mehrere Geräte → Desktops gemeinsam prüfen** ein oder mehrere
freigegebene Geräte auswählen. Im Geräte-Arbeitsplatz zeigt ein Klick auf einen
Desktop dessen Details und letzte Messwerte; bei veralteten Daten wird einmal
pro Besuch eine neue Momentaufnahme angefragt. Der Button **Aktualisieren**
fordert weitere Messwerte an.

Connector 1.4 fragt CPU, RAM, Laufwerk und Netzwerkraten ohne zusätzlichen Dialog
ab. Systemabfragen sind beim Pairing standardmäßig aktiv (Opt-out). Verbindungen
aus der Zeit vor dieser Fähigkeit werden beim ersten Inventarabgleich automatisch
umgestellt. Der native Schalter **Lumen Serververbindung → Automatische
Systemabfragen** oder die Fähigkeit **Systemabfragen ohne weitere Rückfragen**
im Web schalten die Abfragen aus. Die lokale Entscheidung ist an Server und
Gerätekennung gebunden und wird ausdrücklich gespeichert; auch ein Offline-
Ausschalten bleibt über Neustarts wirksam. Vorhandene Version-1-Freigaben bleiben
gültig, erkennbare frühere Deaktivierungen werden nicht überschrieben. Die
Umstellung wird mit dem lokalen Schalter serialisiert und erfolgt nur einmal,
sodass spätere serverseitige Rechteentzüge nicht wieder aktiviert werden.
Keine Shellbefehle, Dateiinhalte, Bildschirmaufnahmen oder zusätzlichen
Administratorrechte werden dadurch freigegeben.

Vor der Messung und unmittelbar vor der Übertragung prüft der Connector lokale
und aktuelle Serverrechte. Auch die Ergebnisannahme prüft `system_read` erneut.
Eine abgelehnte oder verlorene Anfrage öffnet keinen Ersatzdialog. Die bestehende
native Snapshot-Vorschau bleibt ausschließlich für ausdrücklich manuelle Aufrufe
verfügbar; der Verbindungsdienst verwendet sie nicht mehr.

Die Übersicht zeigt jeden Zielstatus einzeln. Offline-Geräte können innerhalb von
fünf Minuten antworten; danach ist die Anfrage abgelaufen. Fehlgeschlagene und
abgelaufene Ziele lassen sich ausdrücklich erneut auswählen/anfragen. Bereits
abgeschlossene Ziele werden durch den Wiederholen-Button nicht erneut ausgeführt;
abgelehnte Ziele werden ebenfalls nicht automatisch wiederholt. Ergebnisse
bleiben erhalten. Die letzte gemeinsame Diagnose wird beim erneuten Öffnen aus
der bestehenden Anfragehistorie geladen (deren Grenze bleibt 50 Anfragen).

## Vertrag

- `POST /api/device-diagnostics`: `request_id` (UUID) und 1–20 eindeutige Geräte-UUIDs.
- `GET /api/device-diagnostics/{request_id}`: Ergebnisse ausschließlich des Besitzers.
- Identische Anfrage-ID und Geräteauswahl liefern dieselben Aktionen; geänderte
  Auswahl unter derselben ID ergibt 409. Bei Antwortverlust wiederholt die UI
  dieselbe Quittung; bewusstes erneutes Anfragen erhält eine neue UUID.
- Vor der Anlage werden alle Geräte in einer Transaktion geprüft. Ein fremdes,
  widerrufenes oder überfülltes Ziel verwirft die gesamte neue Anfrage. Bereits
  gespeicherte Ergebnisse bleiben auch nach Rechteentzug für den Besitzer sichtbar.
- Ausführung, Ablaufzeit, Revisionen und Ergebnisprüfung verwenden die vorhandenen
  `desktop_actions`. Der native Adapter prüft die Gerätefähigkeit weiterhin beim
  Abholen und Bestätigen. Auch ein Serveradministrator kann keine fremden Geräte
  mit diesem Endpunkt ansprechen.
- Migration 042 ergänzt eine optionale Batch-ID samt Eindeutigkeits-/Typgrenze.
  Alte Serverversionen tolerieren diese additive Spalte; ein Rollback muss keine
  Diagnosehistorie löschen. Keine neue Abhängigkeit oder Desktopinstallation nötig.

Abnahme: API-Prüfung mit drei synthetischen Desktops (Erfolg/Fehler/offline),
Wiederholung, veränderter Auswahl, Rechteentzug, fremdem Besitzer und atomarem
Abbruch. Browserprüfung mit Antwortverlust, gezielter Wiederholung, Deutsch/Englisch
und 390/768/1440 px. Native Statusvorschau bleibt Gegenstand des vorhandenen
HTTPS-Livetests, der nun zusätzlich eine Diagnosegruppe erstellt.

Weitere vorhandene Gerätefunktionen (Versionen, Gruppen, delegierte Rechte,
Update-/Dienstaktionen und Zeitpläne) beschreibt [Geräteverwaltung](device-management.md).
Die Diagnosefreigabe allein erteilt keine solchen weitergehenden Befugnisse.

Verifikation der installierten Fassung: 19 betroffene API-/Connector-/Provider-
Regressionstests bestanden; Browserprüfung einschließlich verlorener Antwort und
gezielter Wiederholung bestanden. Echter HTTPS-Gruppenauftrag mit nativer Qt-
Statusvorschau: Ablehnen ohne Messwertübertragung und Zustimmen mit begrenzter
Momentaufnahme, jeweils zweites Offline-Ziel erhalten. Testkonten entfernt.
API-Quellhash und ausgeliefertes Web-Bundle gegen den Build geprüft. Migration 042
lokal aktiv; keine persönlichen Geräteaktionen während der Entwicklung ausgelöst.

## Versionen und Gruppen

Die Geräteübersicht zeigt vom Connector gemeldete Betriebssystem-, Architektur-
und Lumen-/Connector-Versionen mit Meldezeit. Unbekannte Lumen-Versionen bleiben
als nicht gemeldet gekennzeichnet. Unterstützte Aktionen sind keine Freigabe;
die Fähigkeitenprüfung gilt weiterhin bei jeder Ausführung.

Eine Diagnoseauswahl lässt sich als benannte Gerätegruppe speichern und später
laden, ändern oder entfernen. Gruppen gehören zum Konto, umfassen höchstens 20
Geräte und vergeben keine Rechte. Widerrufene Geräte werden nicht erneut ausgewählt.
Bestehende Clients ohne Inventarmeldung bleiben kompatibel.
