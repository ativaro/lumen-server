# Lumen Server · Dokumentation

Lumen Server verbindet Gespräche, persönliche Inhalte und Aufgaben im Browser.
Desktop und Mobile können mit gezielten Freigaben hinzukommen. Der Quellcode des
Servers ist öffentlich; Lumen Mobile ist eine eigene App und nicht Teil dieses Repositorys.

Diese Navigation trennt aktuelle Bedienung von Entwicklungsverträgen und alten
Auslieferungsbelegen. Eine Datumsangabe in einem Testbericht beschreibt den damaligen
Teststand; sie ist keine Zusage, dass ein heute laufender Server dieselbe Version hat.

## Anfangen

| Du möchtest … | Einstieg |
| --- | --- |
| wissen, was Lumen kann | [Lumen Server kennenlernen](../README.md), [Funktionsumfang und Grenzen](../CAPABILITIES.md) |
| eine eigene Instanz installieren | [Selbst bauen mit `./lumen install --build`](../README.md#selbst-bauen-und-mit-einem-befehl-starten); [privater Einzeiler](private-install.md) (setzt ein privates Paketangebot voraus, das noch nicht öffentlich ist) |
| einen vorhandenen Server nutzen | Serveradresse und persönliche Einladung vom Betreiber erhalten |
| eine Instanz betreiben | [Containerbetrieb](../deploy/container/README.md), [Quellcodeweg und Betrieb](../deploy/README.md) |
| ein Gerät verbinden | [Mobile](mobile-access.md), [Geräte und Datenfreigaben](device-data-access.md) |
| verstehen, welche Daten freigegeben sind | [Konten und Ressourcen](account-resources.md), [Sicherheitsgrenzen](../SECURITY.md) |

## Mit Lumen arbeiten

- [Assistentenwerkzeuge](assistant-tools.md), [Personas](personas.md)
- [Projekte und Aufgaben](projects.md), [Projektmaterial und Gespräche](project-conversations.md), [Projektjournal](project-journal.md)
- [Notes](wissen.md), [Notizen bearbeiten](notes-rich-web.md), [Gedächtnis und Lernen](memory/README.md)
- [Dateien](files.md), [Dateiquellen](files-sources.md), [Drive und Ordnerabgleich](drive-sync.md), [Fotos](pictus-integration/bibliothek.md)
- [Reader und Compose](apps.md), [Inbox](inbox.md), [Kalender](calendar-contract.md), [Haushalt](household-contract.md)
- [Code-Sammlung](code-automation.md), [Code & Automation](code-automation-v3.md), [Aufträge steuern](task-control.md)
- [Audio](media-contract.md), [Stimmen und Sprache](voice-contract.md), [Mitteilungen](notifications.md)
- [Vault im Browser](vault-web.md), [Vault mit Geräten abgleichen](vault-sync.md), [Sicherungen](backups.md)

## Geräte, Freigaben und Speicher

- [Desktop-/Mobile-Rechte](device-data-access.md), [Gerät trennen und Daten erhalten](device-disconnection.md)
- [Geräteverwaltung](device-management.md), [Diagnose](device-diagnostics.md), [Wake-on-LAN](wake-on-lan.md)
- [Speicherziele einrichten](storage.md), [Speichergrenzen](storage-safety.md)
- [Synchronisationsgrenzen](sync-security.md), [älterer Notizabgleich](note-sync.md), [Gedächtnisabgleich](memory/sync.md)
- [Vault-Passkeys](vault-device-unlock.md), [Mobile-Vault](vault-mobile-unlock.md), [Remote-Entsperrung und MCP](vault-mcp-sessions.md)
- [Native Serveranbindung](server-desktop-platform.md), [Übergaben zwischen Apps](handoffs.md)

## Betrieb und Entwicklung

- [Zugriffsmatrix](access-matrix.md), [Engine-Isolation](engine-isolation.md)
- [KI- und Suchmodell-Abhängigkeiten](dependencies.md), [Suchmodell einrichten](memory/installation.md)
- [MCP](remote-mcp.md), [delegierte Dienste](service-access.md), [Dienstprüfungen](service-checks.md), [Infrastruktur](infrastructure.md)
- [Server-Updates und private Releases](server-updates.md), [Host-Befehle](host-console.md), [Server-Recovery älterer Installationen](server-recovery.md)
- [Staging-Desktop-Simulator](staging-desktop-simulator.md), [App-Diagnose](app-diagnostics.md)

`deploy/recovery.py` bedient den Export/Restore älterer Quellcodeinstallationen.
Aktuelle Containerinstallationen verwenden den getrennten Rust-Updater.
Vorhandene Laufzeitdaten und private Schlüssel werden nie durch eine
Dokumentationskorrektur migriert oder zurückgesetzt.

## Ältere Pläne und Prüfberichte

Entwurfs- und Abnahmeunterlagen, soweit sie hier liegen, bleiben für Herkunft,
Entscheidungen und Migrationsgrenzen erhalten. Ihr Status steht auf der jeweiligen Seite.

Ein dokumentierter Plan oder ein grüner Einzeltest bedeutet weder eine abgeschlossene
Gesamtumsetzung noch eine aktuelle Produktionsinstallation. Für Bedienung zuerst
die oben verlinkten Anleitungen verwenden.
