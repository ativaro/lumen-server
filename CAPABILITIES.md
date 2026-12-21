# Lumen Server · aktueller Funktionsumfang

Stand der Dokumentation: 24.10.2026. Diese Übersicht beschreibt den veröffentlichten
Quellstand und seine Grenzen. Sie ist keine Behauptung, dass jede Installation
bereits dieselbe Version verwendet.

Lumen Server ist die gemeinsame Grundlage für persönliche Inhalte, Gespräche und
Aufgaben. Er funktioniert im Browser auch ohne Desktop. Lumen Mobile und Desktop
können mit ausdrücklich vergebenen Rechten hinzukommen. Lumen Mobile ist eine eigene
App und nicht Teil dieses Repositorys; ein öffentlicher Dienst wird hieraus nicht abgeleitet.
Lumen Server steht unter [AGPL-3.0-only](LICENSE).

| Bereich | Heute verfügbar | Grenze / maßgebliche Anleitung |
| --- | --- | --- |
| Installation | Selbst bauen mit `./lumen install --build`; ein Befehl installiert Docker aus Ubuntu und ein geprüftes Paket mit festen Container-Images und schaltet den Update-Dienst ein; geführte Konto-, KI-, Speicher- und Geräteeinrichtung | Ubuntu Server 26.04 LTS (x86_64, AVX2, ab zwei Kernen) für den einen Befehl; kein DNS-Installer. [Installation](README.md#installation) |
| Konten | Persönliche Konten, Einladungen, Passphrase, optional TOTP und Recovery-Codes | Kein allgemeiner Passkey-Login oder SSO. [Sicherheit](SECURITY.md) |
| Oberfläche | Deutsch/Englisch, Themes und schmale Ansichten | Panorama ist der verbindliche Designstandard; keine pauschale Zusage vollständiger Umstellung jeder Altansicht. |
| Lumen / Gespräche | Fortsetzbare Gespräche, Dateien als Kontext, native Fachwerkzeuge, Wetter mit Ortsauflösung; im Browser weiterschreiben, während Lumen arbeitet (gelesen vor dem nächsten Schritt) | Modell und konkrete Freigaben erforderlich. [Werkzeuge](docs/assistant-tools.md) |
| Projekte | Materialien, Gespräche und Aufgaben mit eigenen Freigaben und Entwürfen | Kein globaler Arbeitsraum. Originalressourcen behalten ihre Rechte. [Projekte](docs/projects.md) |
| Notes | Richtext, Sammlungen, Tags, revisionsgeschützte Änderungen und KI-Freigaben | Aktueller Desktop öffnet die Server-App; älterer Notizabgleich hat einen eigenen Vertrag. [Notes](docs/wissen.md), [älterer Abgleich](docs/note-sync.md) |
| Gedächtnis | Bestätigte Gedächtnis-Einträge, Lernoptionen, Text- und lokale Bedeutungssuche | Suchmodell erteilt keine zusätzlichen Datenrechte. [Gedächtnis](docs/memory/README.md) |
| Drive | Versionierte Dateien, Ordner, Vorschau, Suche, Freigaben und ausgewählte Desktop-Ordner | Synchronisation ist kein Backup. [Drive](docs/drive-sync.md) |
| Photos | Fotobibliothek aus Drive, Alben, Metadaten, Vorschauen, Analyse und gesperrter Ordner | Formate, Analysemodelle und Browser-Codecs haben eigene Grenzen. [Bibliothek](docs/pictus-integration/bibliothek.md) |
| Reader / Compose | PDFs lesen und Stellen speichern; Texte übersetzen, umformulieren und korrigieren | Ein separater PDF-Verarbeitungsweg ist im Quellcode umgesetzt; reale Provider-/Container- und Auslieferungsprüfungen bleiben eigene Freigabeschritte. [Apps](docs/apps.md) |
| Inbox / Kalender | IMAP/SMTP, Anhänge, Entwürfe, CalDAV und erlaubte Terminänderungen | Senden und Änderungen benötigen die jeweilige Erlaubnis. [Inbox](docs/inbox.md), [Kalender](docs/calendar-contract.md) |
| Code & Automation | Werkzeuge, abgeschirmte Apps, Bausteinabläufe, manuelle und freigegebene automatische Starts | Kein beliebiger Zugriff auf Host-Shell oder Zugangsdaten. [Abläufe](docs/code-automation-v3.md) |
| Aufträge / Routinen | Dauerhafte Queue, Abbruch, Fortschritt, Zeitpläne und Ereignisse | Rechte, die Ruhezeit, Limits und nötige Erlaubnisse bleiben wirksam. [Auftragskontrolle](docs/task-control.md) |
| Audio | Aufnahme/Upload, Transkription, Zusammenfassung, Diktat und Sprachdialog | Passende Modelle und Ressourcen erforderlich. [Audio](docs/media-contract.md) |
| Haushalt | Verträge, Geräte, Belege, Ereignisse und Fristen | Verknüpfte Dateien behalten ihre eigenen Zugriffsrechte. [Vertrag](docs/household-contract.md) |
| Meldungen | Gemeinsamer Lesestatus, Archivieren, Zurückstellen und Erinnerungen | Desktop-Popupregeln und mobile Zustellung sind getrennte Transportwege. [Meldungen](docs/notifications.md) |
| Vault | Verschlüsselte persönliche/gemeinsame Tresore, Web-/Geräteentsperrung und gesonderte Secret-Freigaben | Tresorentsperrung ersetzt keine Erlaubnis für eine Aktion und keinen Serverlogin. [Vault](docs/vault-web.md) |
| Sicherungen | Eigener Menüpunkt, verschlüsselte Gerätebackups, Katalog und begrenzte Wiederherstellungsfreigaben | Gerätesicherung und vollständige Serverwiederherstellung sind verschieden. [Sicherungen](docs/backups.md) |
| Geräte | Desktop und Mobile, Rechteverwaltung, Trennen/verwaiste Bestände und gezielte Datenfreigaben | Verbinden kopiert nicht automatisch alle Daten. [Geräte](docs/device-disconnection.md) |
| Diagnose / Wake-on-LAN | Freigegebene feste Diagnose- und Verwaltungsaktionen, Versand durch ein eigenes Gerät | Kein heimlicher Vollzugriff auf lokale Programme oder beliebige Befehle. [Verwaltung](docs/device-management.md) |
| MCP / Dienste | Gerätegebundene MCP-Werkzeuge und geprüfte delegierte Dienstaktionen | Kein allgemeiner OAuth-MCP-Verzeichnisdienst. [MCP](docs/remote-mcp.md), [Dienste](docs/service-access.md) |
| Infrastruktur | Fremde IT-Systeme über SSH, die Web-Schnittstelle eines Dienstzugangs oder vorhandene Remote-MCP-Verbindungen: Zustandsprüfung, Befunde, eingelesene Fakten, Upgrade-Pläne; Bestand der Umgebung in neun Bereichen (Compute, Storage, Netzwerk, Sicherheit, Dienste, Sicherung, Arbeitsplätze, Umgebung, Cloud), nach Aufgabe der Bausteine, getrennt in Systeme und die Dienste, die sie bereitstellen (Freigaben, Mounts), eingelesen über die Systeme; Quellen (Cluster, Virtualisierung, Cloud-Konto); eine Notes-Sammlung „Infrastruktur“ mit einer Notiz je System (Steckbrief, Änderungsprotokoll) und einer je Aufgabe (ein Abschnitt je System, Freigabe je System); Aufgaben (vom Besitzer freigegebene Befehle je System), frei beschrieben oder aus einer von 19 Vorlagen entworfen, auf einem oder mehreren Systemen wiederholt ausführen, von Hand oder nach Zeitplan (täglich, wöchentlich, monatlich um 7 Uhr); ändernde Befehle und Aufrufe freigegebener Aufgaben nur, wenn der Besitzer jede Ausführung erlaubt; Aktionen am Baustein im Bestand (Starten, Stoppen, Neu starten, auch für mehrere Bausteine nacheinander; Sicherungspunkt anlegen, Auf Sicherungspunkt zurücksetzen mit Rückweg, Löschen mit eingetipptem Namen, je einzeln; als Zeilen der freigegebenen Aufgabe „Steuern“, mit dem Klick auf „Ausführen“ erlaubt der Besitzer genau diese Zeilen, danach Nachprüfung), Bereitstellen eines neuen Bausteins auf einem System (Zeile der freigegebenen Aufgabe „Bereitstellen“, mit dem Klick auf „Anlegen“ erlaubt der Besitzer genau diese Zeilen) und der Betrieb je Baustein; Not-Aus | Bauschritt 4: Lesen ohne Rückfrage, Ändern nur an freigeschalteten Systemen und nur mit Erlaubnis im Browser; kein Probelauf, kein Wartungsfenster, kein Ändern ohne Erlaubnis (auch nicht nach Zeitplan), keine regelmäßige Zustandsprüfung; MCP-Systeme bleiben lesend. [Infrastruktur](docs/infrastructure.md) |

## Daten- und Ausführungsmodell

Konten, Ressourcenrechte, Projekte, Gerätefähigkeiten und ausdrückliche
KI-Freigaben sind eigenständige Grenzen.
[Kontobezogene Ressourcen](docs/account-resources.md).

Ein nativer Rust-Dienst und PostgreSQL verwalten Daten und Rechte. Dauerhafte Aufträge
führt ein getrennter nativer Worker aus. OpenCode ist eine gepinnte,
abgeschirmte Engine. Optionale Speicherziele dürfen Chat und Einstellungen nicht
blockieren. [Sicherheit](SECURITY.md).

Für Installation, Alltag, Entwicklung und historische Nachweise gibt es einen
[gemeinsamen Dokumentationseinstieg](docs/README.md).
