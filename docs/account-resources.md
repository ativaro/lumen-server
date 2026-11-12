# Persönliche Apps und eigenständige Projekte

Drive, Photos, Notes, Inbox, Audio Studio, Haushalt und die persönlichen
Einstellungen gehören zum angemeldeten Konto. Ein Projekt ist keine Voraussetzung
für deren Nutzung und kein globaler Filter. Listen enthalten nur Ressourcen, die
das Konto aktuell lesen darf. Neue Inhalte entstehen im persönlichen Ziel oder
im ausdrücklich gewählten Ordner; vorhandene Ressourcen behalten ID und Rechte.

Projekte verknüpfen ausgewählte Materialien, Gespräche und Aufgaben. Eine
Projektmitgliedschaft gewährt keine zusätzlichen Rechte an Originalen. Entfernen
einer Referenz löscht das Original nicht. Projektbezogene Fragen verwenden explizit
gewählte Quellen und erzeugen einen persönlichen Gesprächsauftrag.

## Schnittstellen

- `/api/me` und `/bridge/me` liefern Kontodaten und `can_create`, keine globale
  Bereichsauswahl. Ressourcen liefern ihr eigenes `can_write`.
- Öffentliche Neuanlagen verwenden keine `workspace_id`. Fortsetzungen und
  Bearbeitungen lösen Ziel und Rechte aus der konkreten Ressourcen-ID auf.
- Unbekannte Abfrageparameter wählen kein Ziel und werden wie überall behandelt.
  Alte gespeicherte Schreibanfragen dürfen nur ihre unveränderten Receipts
  wiederholen oder die Gleichheit mit einem bereits ressourcenseitig bestimmten
  Ziel prüfen.
- KI-Listen filtern bei geteilten Antworten den Empfängerkreis vor Pagination;
  explizite unzulässige Quellen werden abgewiesen. Veröffentlichung privater
  Gesprächsinhalte an zusätzliche Leser benötigt eine manuelle Vorschau.

## Bestandsmigration

Migration 105 trennt Projektidentität und Mitgliedschaften vom Speicher;
106 führt eigene Fotobibliothek-IDs ein; 107 trennt Albumreferenzen vom Speicher
und prüft weiterhin Album- und Originalrechte. Keine Originale werden allein
wegen dieser Umstellung gelöscht oder in ein anderes Konto verschoben.

Migration 159 hat die früheren Bereichstabellen und ihre Spalten entfernt;
Besitz und Rechte laufen über `data_owner`. Unveränderliche Receipts
(`legacy_*`-Spalten), verschlüsselte Konfigurationen und alte lokale
Warteschlangen können noch frühere Kennungen enthalten; sie wählen kein Ziel.

Alte Desktop-Drive-Bindungen eines ganzen Bereichs ohne konkrete Ordner-ID werden
angehalten. Dateien, Staging und Queue bleiben erhalten. Sie dürfen nicht durch
Entfernen und Neuanlegen ersetzt werden. Der aktuelle bedienbare Migrationsweg
mit Vorschau, Receipt und Konflikterhalt ist in [Drive-Abgleich](drive-sync.md)
beschrieben; dessen Laufzeitabnahme bleibt releasegebunden. Neue konkrete Ordnerbindungen und
bereits eindeutig gebundene Ressourcen sind davon getrennt.

## Prüfstand

Der gemeinsame lokale Backend-/Browserstand ist geprüft; ein Quellencheck ist
keine Bestätigung der installierten Version. Staging, Simulatoren und Produktion
werden als zusammengehöriger Kandidat mit Sicherung und Rückweg abgenommen.
Historische Abnahmeberichte beschreiben ihren damaligen Vertrag und sind kein
Beleg für einen aktuellen globalen Projekt-/Arbeitsraummodus.
