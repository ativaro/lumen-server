# Lumen Staging Simulator

Dieses Werkzeug ist eine **lokale, bereits eingerichtete Entwicklungsfixture**,
kein Bestandteil der normalen Lumen-Serverinstallation. Es benötigt die unten
benannten passenden Desktopmodule und Testprofile. Historische native Notes-/
Projektprüfungen dürfen nicht als Nachweis aktueller, inzwischen serverbasierter
Desktop-Oberflächen ausgegeben werden. Für einen neuen Kandidaten müssen dessen
Module und die tatsächlich benötigten Tests gezielt zugeordnet werden.
Die dokumentierten erfolgreichen Stagingläufe gelten für den 11.10.2026.


Lokales Steuerfenster mit zwei synthetischen Desktop-Profilen und einem eigenen
Nicht-Admin-Konto auf `https://lumen-staging.example.com`. Der Simulator verwendet
die vorhandenen nativen Abgleichmodule und echte HTTPS-Endpunkte. Staging ist
fest vorgegeben; Produktion und nicht markierte Desktop-Profile werden abgewiesen.

## Benutzung

Im Startmenü **Lumen Staging Simulator** öffnen. **Staging öffnen** führt zu den
Geräten. Im Browser mit dem Testkonto anmelden; E-Mail und Testpasswort lassen
sich im Fenster kopieren. Die Passwort-Zwischenablage wird nach 30 Sekunden
geleert, sofern sie noch denselben Wert enthält. Bestehende Browser-Anmeldungen
werden nicht automatisch umgestellt.

- **Desktop A/B verbunden:** Projekt-, Notiz- und Drive-Abgleich alle zehn Sekunden, solange das Fenster
  offen bleibt. Abwählen stoppt den Kontakt dieses Profils. Der Server zeigt
  nach etwa 90 Sekunden „Nicht erreichbar“. Schließen stoppt beide Profile.
- **Jetzt abgleichen:** nur die angekreuzten Profile abgleichen.
- **Funktionen testen:** beide Profile verwenden, auch wenn sie zuvor offline
  geschaltet waren. Sechs Prüfgruppen mit echten Serverdaten und einem Bericht.
  Tresor und Backup werden über diesen Testknopf geprüft, nicht bei jedem periodischen Abgleich.
- **Gerätestatus:** serverseitige Kennungen, letzten Kontakt und Backupzeit anzeigen.

Ein laufender Test verhindert das Schließen des Fensters, bis seine begrenzten
Netzwerk-/Prozessaufrufe abgeschlossen sind. Fehler stoppen automatische Wiederholungen;
mit „Jetzt abgleichen“ lässt sich nach Behebung fortsetzen. Berichte bleiben beim
nächsten Hintergrundabgleich sichtbar.

## Prüfungen

| Prüfung | Beleg |
| --- | --- |
| Kopplung | Kurzlebige Pairing-Anfrage, Vorschau mit Konto-/Origin-Prüfung, Freigabe, eigene Token A/B |
| Projekte, Notizen, Drive | Native Daten von A über Staging nach B; Serveränderung zurück zum Desktop |
| Offline-Konflikt | Lokale Bearbeitung ohne Netzwerk; parallele Serveränderung; beide Notizfassungen bleiben erhalten und erreichen B |
| Vault | Echtes synthetisches KDBX, verschlüsselt übertragen, Download-Hash geprüft, auf B geöffnet; Wiederholung nutzt natives CAS-geschütztes Übernehmen |
| Backup | Restic init/backup, `check --read-data`, Restore in temporären Ordner, exakter Inhaltsvergleich; echte Backup-Statusmeldungen |
| Systemdiagnose | Auftrag → Übernahme → Ergebnis; ausdrücklich synthetische CPU/RAM/Platten-/Netzwerkwerte |
| Rechte | Drive-Recht entziehen → 403 → ursprüngliche Rechte wiederherstellen |
| Widerruf | Drittes separates Testgerät widerrufen → alter Token erhält 401 |
| Neuer Lifecycle | Wenn ausgerollt: native Trennung, sichtbarer Orphan, Aufbewahrungsentscheidung; sonst `UNAVAILABLE`, kein Erfolg |

Der Simulator führt keine vom Server gelieferten Shellbefehle aus und startet
keine Desktop-Anwendungen. KDE, GUI-Fernsteuerung, Wake-on-LAN, Updates, reale
Hardware, KI-/Providerantworten und Passkeys werden nicht abgenommen. Das
Steuerfenster ist keine vollständige Desktop-VM und kein dauerhaft im Cluster
laufender Agent. Tresordaten und Backups sind echte verschlüsselte Testdaten;
das feste Tresor-Testpasswort ist ausdrücklich nicht für persönliche Daten geeignet.

## CLI und Einrichtung

Voraussetzungen dieser Entwicklungsinstallation: `/usr/bin/python` mit PySide6,
ein benachbartes Desktop-Repository (früherer Prototyp, Ordner `files`; nicht Teil dieses Repositorys), `.runtime/restic` und der
installierte Labor-Broker `~/.local/share/lumen/vault-lab/bin/lumen-vault-lab-broker`.
TLS-Zertifikate werden normal geprüft. Der Staging-Hostname muss vom Host aus
auflösbar und erreichbar sein. Es werden keine Abhängigkeiten nachinstalliert.

Aus dem `lumen-server`-Repository:

```sh
python scripts/staging_desktop_simulator.py gui
python scripts/staging_desktop_simulator.py status
python scripts/staging_desktop_simulator.py tick --profiles A
python scripts/staging_desktop_simulator.py test
```

Nur für eine neue Simulatorinstallation, mit einer privaten JSON-Datei mit den
Feldern `email` und `password` des Staging-Administrators:

```sh
python scripts/staging_desktop_simulator.py setup --admin-file /privater/pfad/staging-admin.json
```

Dabei wird über eine Einladung ein eigenes Konto erstellt. Der Admin-Zugang
wird weder in das Simulatorprofil kopiert noch für Tests verwendet. Wiederholtes
Setup verwendet vorhandene Profile. Ein vorübergehend verlorener Antwortweg bei
der Registrierung kann mit demselben Zustand erneut versucht werden.

Test-Exitcodes: `0` vollständig bestanden, `1` Fehler, `2` keine Fehler in den
verfügbaren Prüfungen, aber Funktionen fehlen auf dem Zielserver.

## Daten und Grenzen

Zustand liegt unter `~/.local/state/lumen-staging-simulator` (0700), Zugang und
Token in privaten JSON-Dateien (0600). A/B haben jeweils eigenes HOME, XDG,
SQLite, Notizen-, Drive-, Vault- und Backup-Verzeichnis. Kindprozesse erhalten
keine persönlichen Umgebungsvariablen, D-Bus-Verbindung, Modellschlüssel oder
persönliche Sync-Konfiguration. Das ist eine Testprofil-Isolation, keine
Sandbox für beliebigen fremden Code.

`last-report.json` enthält Prüfergebnisse und Hashes der wichtigsten verwendeten
nativen Module. Der Simulator verwendet den aktuellen Quellstand; diese Hashes
machen die getestete Clientfassung nachvollziehbar. Keine Server-Images werden
durch das Programm gebaut oder ausgerollt.

Testdaten bleiben absichtlich erhalten, damit sie im Server geprüft werden können.
Jeder Testlauf legt ein kleines Projekt, Notizen/Konfliktkopien, eine Vault-Version,
einen Backup-Snapshot und ein widerrufenes Lifecycle-Testgerät an. Es gibt keine
automatische Löschung. Das Testkonto kann bei abgeschlossenen Tests über die
Serververwaltung deaktiviert werden; das löscht keine Daten oder Backups.

## Verifikation vom 11.10.2026

Alle acht Prüfgruppen bestanden gegen das reale Staging mit Seaweed-Speicher, auch
bei wiederholten Läufen. Browser zeigt A/B, den synthetischen Systemstatus,
Backup und den Offlinezustand. Qt-Steuerfenster startet den echten Testprozess
und kennzeichnet fehlende Funktionen sichtbar. Boundary- und UI-Tests prüfen
Produktionssperre, Profile, Rechte auf lokalen Dateien, Umgebungsisolation,
Registrierungswiederholung und Fehler-/Teilabschlusszustände.

Der Trennungs-/Orphan-/Aufbewahrungsablauf und die Freigabe ganzer Datenbereiche
sind in der laufenden Staging-Version enthalten. Letzter vollständiger Lauf am
11.10.2026 um 18:42:50 UTC: achtmal `PASS`, keine fehlende Funktion.
Zusätzlich wurde ein isolierter Desktop über zwei echte HTTPS-Origins
(lokaler Testnutzer → Staging → zurück) geprüft: Widerruf, neue Scopes,
behaltene lokale Dateien und neue Schlüssel beim Rückweg. Dieser Betreibercheck
liegt unter `.runtime/device-data-access/cross-origin-check.py`; der normale
Simulator bleibt technisch auf Staging begrenzt.

## Selbstständige Bedienprüfungen

Zusätzlich zur CLI kann `QTest` das echte Steuerfenster bedienen, auch ohne
Bildschirmfreigabe und ohne den persönlichen Desktop zu steuern:

```sh
python scripts/check_staging_desktop_ui.py --offline
python scripts/check_staging_desktop_ui.py
```

Der lokale Lauf nutzt ein temporäres synthetisches Konto ohne Netzwerkzugriffe
und prüft beide Geräteschalter, den Offline-Knopfweg und die sichtbare Meldung für
fehlende Funktionen. Der Staging-Lauf klickt zusätzlich Gerätestatus, Abgleich
und Funktionstests; deren echte Worker und Exitcodes müssen erfolgreich sein.
Er legt dieselben Testdaten wie der vorhandene Funktionstest an. Kein Produktionszugriff.

Ergebnis und Screenshot: `~/.local/state/lumen-staging-simulator/ui-reports/`.
Exit 0 = bestanden, 1 = fehlgeschlagen, 2 = durch nicht erreichbares Staging
blockiert. Ein HTTP-Fehler wird nicht als Erfolg gewertet. Jeder Worker erhält
maximal 15 Minuten; nach einem Timeout vor Wiederholung etwaige Kindprozesse prüfen.
Keine Garantie für vollständige KDE-/Hardware-/Modellbedienung.

Mobile Gegenstelle: `lumen-mobile/scripts/test-ui` und
`lumen-mobile/tasks/autonomous-simulator-tests.md`. Diese verwendet Apples
XCTest auf dem Mac und liefert UI-Screenshots samt strukturiertem Ergebnis zurück.
