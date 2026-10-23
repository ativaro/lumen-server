# Lumen Sicherungen

Die Sicherungsansicht verwaltet die auf Lumen Server abgelegten, verschlüsselten
Gerätesicherungen des angemeldeten Kontos. Eine Gesamtsicherung des Serverbetriebs
ist ein anderer Vorgang: siehe [Server-Wiederherstellung](server-recovery.md).

## Stände finden und wiederherstellen

Monate, Gerätesuche, Markierungen, Prüfstatus und serverseitige Seitennavigation
halten auch große Kataloge bedienbar. Die Details gehören immer zum ausgewählten
sichtbaren Stand. Zeitangaben und Monatsgrenzen verwenden UTC; die Darstellung
der Zahlen und Datumsnamen folgt der gewählten Lumen-Sprache.

Das Quellgerät oder ein berechtigtes Wiederherstellungsgerät meldet den Katalog nach Sicherungen, Prüfungen und beim Öffnen der
Standliste im lokalen Sicherungsbereich von Lumen System. Gemeldet werden ausschließlich Snapshot-ID, Zeitpunkt und,
falls im Restic-Stand vorhanden, Datenmenge und Dateianzahl. Dateipfade, Inhalte,
Tags, Hostnamen und Sicherungsschlüssel gehören nicht zum Katalog. Ältere Clients
bleiben verwendbar; ohne Katalog zeigt die Ansicht die vorhandenen Gerätestände
und erklärt, wie die Details mit einem aktualisierten Client gemeldet werden.
Die Meldung hält fest, welches Gerät den Katalog geliefert hat.
Ein Katalogausfall macht eine erfolgreiche verschlüsselte Sicherung nicht ungültig.

Der Restore-Assistent führt durch Quelle, Zielgerät, Auswahlabsicht und Zugriff.
Die eigentliche Inhaltsauswahl und Wiederherstellung erfolgen im lokalen
Sicherungsbereich des Zielgeräts (heute Lumen System; ältere Clients nennen ihn
Vault). Der persönliche Passworttresor ist davon getrennt. Für ein anderes Gerät bestätigt der Nutzer ausdrücklich
eine einstündige, lesende Freigabe für die **gesamte Gerätesicherung**. Die Auswahl
eines Stands in der Übersicht verengt diesen bestehenden Repository-Zugang nicht.
Die Webansicht erhält keine Zugangstoken. Eine Freigabe erscheint nicht als
abgeschlossener Restore; tatsächliche Abläufe werden vom ausführenden Gerät gemeldet.
Die lokale Wiederherstellung legt einen neuen Unterordner an und überschreibt keine Originale.
Eine mehr als 15 Minuten alte laufende Meldung erscheint als „Keine aktuelle
Statusmeldung“, nicht als bestätigter Abbruch. Ein vollständiger Check über eine
Wiederherstellungsfreigabe aktualisiert den Prüfzeitpunkt der geprüften Quelle.

## Speicher, Markierungen und Aufbewahrung

Objektspeicher werden über ihren Sicherungsobjektkatalog erfasst. Beim bisherigen
Rest-Server werden Konfiguration und die fünf Blob-Arten über dessen REST-v2-API
gezählt, ohne Daten zu entschlüsseln. Höchstens zwei solcher Erfassungen laufen pro
API-Prozess; Listen und Gesamtdauer sind begrenzt. Bei nicht vollständig lesbaren
Quellen zeigt die Oberfläche einen Teilstand oder einen Fehler, keinen erfundenen
Nullverbrauch. Die Anzeige misst gespeicherte verschlüsselte Dateibytes, keine
Dateisystem-Blockreserve. Das Limit gilt je Gerät, nicht als gemeinsamer Speicherpool.

Markierungen und eigene Namen bleiben beim erneuten Melden eines Stands erhalten.
Die Aufräumvorschau berechnet tägliche, wöchentliche und monatliche Haltepunkte,
behält wichtige Stände sowie den neuesten Stand und nennt die übrigen Kandidaten.
Sie löscht nichts und aktiviert keinen automatischen Löschplan. Gemeinsam verwendete
Blöcke verhindern eine verlässliche Freigabeprognose allein aus Snapshot-Größen.
Der vorhandene Append-only-Schutz bleibt vollständig erhalten.

## Schnittstellen

Alle Web-Schreibzugriffe verwenden die vorhandenen Sitzungs-, Origin- und
CSRF-Prüfungen. Alle Lese- und Schreibabfragen beschränken sich auf das eigene Konto.

| Schnittstelle | Berechtigung und Verhalten |
| --- | --- |
| `POST /bridge/backup-catalogue` | Gekoppeltes Quellgerät mit `backup`; höchstens 500 Metadatensätze, keine fremden Felder |
| `GET /api/backups/catalogue` | Eigene Stände, Filter und begrenzte Seiten; keine Tokens |
| `GET /api/backups/overview` | Eigene Geräte, Monate, bekannte Speicherwerte und gemeldete Abläufe |
| `GET /api/backups/{device}/usage` | Speichererfassung ausschließlich für ein eigenes Gerät |
| `POST /api/backups/{device}/snapshots/{snapshot}/mark` | Markierung und Name eines eigenen Stands |
| `GET /api/backups/{device}/retention-preview` | Reine Berechnung, keine Speicherung oder Löschung |
| `POST /api/backups/{source}/recovery` | Bestehende einstündige Restore-Freigabe für ein eigenes Zielgerät |
| `POST /bridge/backup-recovery/{grant}/catalogue` | Nur das Zielgerät einer gültigen Freigabe ergänzt den Katalog der verlorenen Quelle |
| `POST /bridge/backup-recovery/{grant}/status` | Nur das berechtigte Zielgerät einer gültigen Freigabe meldet Check/Restore |

Migration 146 ergänzt Katalog und Ablaufverlauf additiv. Bestehende verschlüsselte
Repositories, Gerätezuordnungen und Zugangsrechte werden nicht migriert.

Das Restic-JSON und das REST-v2-Listenformat folgen der
[Restic-Scripting-Dokumentation](https://restic.readthedocs.io/en/stable/075_scripting.html)
und der [REST-Referenz](https://restic.readthedocs.io/en/stable/100_references.html#rest-backend).

Vollständige Prüfungen erhalten vor dem eigentlichen Leselauf eine vom Server
gesetzte Prüfgrenze. Nur bis dahin bekannte Stände bekommen nach Erfolg einen
Prüfzeitpunkt; parallel neu gemeldete Stände bleiben ungeprüft. Alte Clients melden
weiter den allgemeinen Gerätestatus, vergeben aber keine neuen Prüfzeitpunkte im Katalog.
