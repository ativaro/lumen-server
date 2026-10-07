# Gezielte Desktop-Verwaltung

Unter **Geräte → Verbindung → Freigegebene Fähigkeiten** ist „Lumen-Dienste und Updates verwalten“
standardmäßig aus. Zusammen mit „Übergaben an diesen Desktop“ erlaubt sie feste
Verwaltungsaktionen über den laufenden Verbindungsdienst. Eine einmal erlaubte
Aktion benötigt keine zusätzliche lokale Dialogbestätigung.

- Dienste prüfen: Status von Lumen-Wächter, Auftragsdienst und Verbindungsdienst.
- Lumen-Wächter oder Auftragsdienst neu starten; kein Neustart des Connectors selbst.
- Lumen-Update prüfen: der vorhandene Updater ermittelt die Revision.
- Geprüftes Lumen-Update installieren: exakt diese Revision über den bestehenden
  Updater, einschließlich dessen Dateiprüfung und Sperre. Keine Systempakete und
  keine beliebigen Befehle. Falls die vorhandene Installation Betriebssystemrechte
  benötigt, bleibt deren lokale Autorisierung erforderlich.

**Verwaltung freigeben** berechtigt ein anderes aktives Lumen-Konto nur für die
gewählten Aktionen. Ein Serveradministrator erhält keine impliziten Geräterechtе.
Ändern oder Widerrufen einer Freigabe entwertet noch wartende Aufträge. Jede Aktion
prüft die Rechte unmittelbar vor Ausführung erneut. Bereits begonnene lokale
Betriebssystemaktionen lassen sich durch Widerruf nicht rückwirkend zurücknehmen.

Pro Ziel eigener Status, 30 Minuten Gültigkeit und feste Quittung. Eine verlorene
Antwort wird mit derselben Anfragekennung abgefragt. Der Connector protokolliert
die Lieferung vor dem Start und wiederholt keine möglicherweise ausgeführte Aktion.
Ein Prozessabbruch kann daher einen unbestätigten statt fälschlich erfolgreichen
Status hinterlassen. Es gibt keine automatische Wiederholung von Installationen.

## Zeitpläne und Ringe

Die ausgewählte Aktion und Zielgeräte können als stündlicher, täglicher oder
wöchentlicher Zeitplan ab einem gewählten Zeitpunkt gespeichert werden. Eine
Gruppe dient zur Auswahl; spätere Gruppenänderungen erweitern keine Freigabe.
Pilot-/Produktivringe sind benannte Gruppen mit getrennten Zeitplänen. Installationen
bleiben auf die ausdrücklich geprüfte Revision festgelegt, nicht auf „jeweils neueste“.
Fehlende Rechte oder eine volle Gerätewarteschlange pausieren den Plan sichtbar.
Ein verpasster Lauf wird einmal nachgeholt, kein Rückstau abgearbeitet. Entfernen
eines Zeitplans stoppt künftige Läufe; bereits erteilte Aufträge behalten ihre Frist.


## Geräte-Arbeitsplatz (Connector 1.3)

Die Einzelgeräteansicht zeigt unterstützte und freigegebene Operationen direkt
beim ausgewählten Desktop. `system_read` erlaubt dem Besitzer auch die festen
lesenden Operationen `services` und `update-check`; lokal ist dafür die einmalige
Systemfreigabe erforderlich. Neustarts und Installation bleiben an `manage`
gebunden. Delegationen setzen weiterhin `manage` und ihre konkreten Rechte voraus.
Ein Leserprofil kann keine Neustarts oder Updates installieren. Einzelne
Änderungsaufträge werden im Browser bestätigt; zusätzliche native Dialoge sind
für diese freigegebenen festen Operationen nicht nötig.

Gruppen, delegierte Verwaltung und Zeitpläne bleiben über **Mehrere Geräte** bzw.
**Verbindung → Verwaltung freigeben** verfügbar.
