# Lumen Mobile: zusätzliche Serverbereiche

## Dauerhafte Geräteverbindung

Die Zugangssitzung bleibt auf sieben Tage begrenzt. Ein authentifiziertes Mobilgerät
kann mit `PUT /api/auth/mobile/renewal` einen Erneuerungsschlüssel registrieren und
mit `POST /api/auth/mobile/renew` die Sitzung erneuern. Der Server speichert dessen
Hash; der zufällige Schlüssel bleibt im gerätegebundenen iOS-Schlüsselbund.
Die App speichert nächsten Schlüssel und Vorgangs-ID vor dem Versand. Eine
wiederholte Anfrage mit demselben alten Schlüssel, Folgeschlüssel und Vorgang erhält
dieselbe verschlüsselt zwischengespeicherte Antwort. Andere Wiederholungen werden abgewiesen.

Die Erneuerung hängt am bestehenden Benutzer, Mobilgerät und Sitzungsdatensatz.
Kontowiederherstellung, Abmelden oder Gerätewiderruf entfernen diese Berechtigung.
Aktuelle Gerätefreigaben gelten weiterhin. Die Erneuerung entsperrt keinen Tresor.
Push bleibt bei einer gültigen dauerhaften Kopplung auch nach Ablauf des Zugangstokens
möglich; Opt-in, Benutzerzustand und Berechtigungsrevision werden weiterhin geprüft.
Bei schon abgelaufenen Sitzungen ohne registrierten Schlüssel ist einmalig eine
reguläre Anmeldung erforderlich; Bestandsdaten werden nicht umgeschrieben.

Prüfungen: `tests/test_mobile_renewal.py`, Mobile `MobileRenewalTests`,
`MobileRenewalTransportTests` und `MobileRenewalRecoveryUITests`.

## App-Freigaben

Der mobile App-Katalog liegt unter `GET /api/mobile/catalog`. `supported_apps` nennt die vom Server unterstützten Bereiche; `apps` enthält
die für das aktuelle Gerät erlaubte Teilmenge. Aktuelle mobile Oberflächen können
unterstützte, aber nicht freigegebene Apps deshalb mit Schloss anzeigen. Persönliche Inhalte bleiben
kontogebunden; Projekte sind ausdrücklich verknüpfte Sammlungen bestehender Quellen.

Zusätzliche mobile Freigaben:

| Bereich | Zugriff |
|---|---|
| `projects` | Projektliste, Journal und berechtigte verknüpfte Quellen lesen |
| `code` | Code-Sammlung/Definitionen lesen, bestehende isolierte kleine App laden |
| `notifications` | Eigene Mitteilungen lesen und revisionsgebundenen Zustand ändern |
| `translate` + `tasks` | Textverarbeitung ohne Werkzeuge, Fortschritt und Ergebnis |

Bestehende Kopplungen erhalten keine neuen Bereiche durch ein Update. Der
Kontoinhaber verwaltet sie unter Geräte → Serverdaten. Neue Kopplungen enthalten
die unterstützten Bereiche; unbenötigte Bereiche können entzogen werden.

`GET /api/tasks` liefert mobilen Sitzungen nur Metadaten. Einzelne Antworten
liegen weiterhin unter `GET /api/tasks/{id}`. Browser-/Desktopverträge behalten
ihre bisherige Darstellung. Die vorhandenen Ressourcen- und Kontorechte gelten
zusätzlich zur Gerätefreigabe.

Gespeicherte Änderungsvorschläge können mobil geprüft und entschieden werden.
Neben `tasks` brauchen Notes-Vorschläge `notes`, Gedächtnisvorschläge
`memory_sync`; verknüpfte Notizen brauchen ebenfalls `notes`. Vorschau und
Entscheidung prüfen diese Rechte; die Entscheidung sperrt die aktuellen mobilen
Freigaben in ihrer Transaktion. Dokumentrevision, Ablauf, unveränderlicher
Vorschlag und bereits erfolgte Entscheidung bleiben maßgeblich. Unklare Antworten
werden nachgelesen, nicht als neue Änderung eingereicht.

Unklassifizierte Routen bleiben für mobile Sitzungen gesperrt. Insbesondere
werden Code-/Projektbearbeitung, beliebige Geräteadministration und allgemeine
Dienstzugriffe durch diese neuen Leserechte nicht freigegeben. Die Server-
Anmeldung ersetzt keine Tresorentsperrung.

Abnahme: `tests/test_mobile_hub.py`, `tests/test_mobile_scopes.py`,
`tests/test_mobile_login.py` und `tests/test_proposals.py`; zusätzlich getrennte
native Staging-Bedienprüfungen im Mobile-Repository.

## Bereitstellung 17.10.2026

Auf Staging und Produktion mit bestehenden Daten/Rechten geprüft. 32 fokussierte
Serverprüfungen bestanden, einschließlich kleiner Code-Apps und responsivem
Vorschau-Rahmen. Native Build-13-Prüfungen sowie Browser-Gerätefreigaben und
Desktop-A/B-Bestandsprüfungen ergänzen die API-Tests. Keine neue Abhängigkeit oder
Datenbankmigration. Verschlüsselte Sicherungen zurückgelesen; Produktionsdaten
und vorhandene Gerätefreigaben vor/nach dem Wechsel hashgleich.

Code- und Projektbearbeitung, Geräteadministration und weitere Server-Apps
werden damit nicht zusätzlich für mobile Sitzungen freigegeben. Legacy-
Speicherfelder in der Datenbank bleiben interne Migrations-/ACL-Grenzen; es gibt
keinen neuen Produktbereich oder globalen Projektmodus.
