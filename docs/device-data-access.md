# Lumen: Kontodaten und Gerätezugriff

Nutzervertrag vom 11.10.2026. Auf Staging, Produktion und lokal installiert.
Example Org ist mit Produktion verbunden; Nachweise und Rückweg stehen in
`../tasks/example-org-production-switch.md`.

## Verhalten

- Trennen widerruft Geräte- und Backupzugriff. Das Gerät bleibt als verwaist
  sichtbar. Servergebundene Ansichten verlieren ihre Verbindung; heruntergeladene
  Originale, lokale Notizen, Projekte und Tresore werden nicht gelöscht.
- Daten gehören dem Konto/Arbeitsraum. Der Kontoinhaber entscheidet am Server
  über Aufbewahren, Löschen in der jeweiligen App oder Bereitstellen für Geräte.
- Freigaben gelten für ganze Bereiche: alle Projekte, Notizen, Drive-Dateien,
  Gedächtnis, Gespräche/Ergebnisse, Tresor und Einstellungen. Sie verwenden die
  bestehenden Gerätefähigkeiten und Arbeitsraumrechte; kein zweites Rechtesystem.
  Ein Ersatz-PC wird neu gekoppelt und erhält frische Schlüssel. Mehrere Geräte
  dürfen gleichzeitig dieselben Bereiche erhalten. Keine automatische Vererbung
  oder Übertragung von Schlüsseln eines getrennten Geräts.
- Geräte → Serverdaten zeigt und ändert diese Freigaben. Verbindungsrechte für
  Systemabfragen/Verwaltung bleiben erhalten. Gleichzeitige Änderungen werden
  über die bestehende Rechteversion erkannt, nicht überschrieben.
- Datenfreigabe erlaubt den jeweiligen Zugriff und Abgleich; sie startet keinen
  Upload lokaler Inhalte. Am Desktop richtet der Nutzer den Abgleich unter
  Einstellungen → Server & Synchronisation ausdrücklich ein. Ein bestehender
  lokaler Bereich darf beim Wechsel nicht still an ein anderes Konto gebunden
  werden. Eine Freigabe ist kein neuer Filter für den Kontext von Server-KI-Aufträgen;
  hierfür gelten weiterhin die gesonderten Wissens- und KI-Freigaben.
- Backup-Historien bleiben gerätegebunden. Die bestehende zeitlich begrenzte
  Recovery-Freigabe stellt alte Sicherungen einem anderen Gerät bereit, ohne
  das alte Gerät zu reaktivieren. Der Schlüssel bleibt beim Nutzer.

## Example Org

Alter Serverbestand und alte Sicherungshistorie bleiben auf dem lokalen Server.
Produktion beginnt mit neuen Backups. Die vorhandenen lokalen Daten bleiben auf
einem internen System. Es gibt keinen Auftrag, die frühere Titelliste nach Produktion zu migrieren.

## Schnittstelle und Änderungspunkte

`GET /api/devices/{id}/data-access`: `areas`, `revision`, `revoked`.
`PUT /api/devices/{id}/data-access`: `areas` (Liste vorhandener Datenfähigkeiten),
`revision` (erwartete Rechteversion). Eigentümerprüfung, 404 für fremde Geräte,
409 für verwaiste Geräte oder überholte Version, 422 für unbekannte Bereiche.
Nicht-Datenfähigkeiten bleiben erhalten; unveränderte Wiederholung ist sicher.

Quellen: `server/device_data.py`, `server/devices.py`, `web/src/device-data.tsx`,
`web/src/devices.tsx`, `web/src/device-pairing.tsx`,
`desktop/lumen_connect_gui.py` und dessen passendes natives Spiegelmodul.
Kein neues Datenmodell und keine zusätzliche Abhängigkeit.

## Abnahme

`tests/test_device_data.py`: Eigentümergrenzen, mehrere Geräte, Bereichszugriff,
Versionskonflikte, Wiederholung, Erhalt anderer Rechte und Daten nach Trennung.
`python scripts/check_native_pairing.py`: Kopplung ohne lokale Upload-Aktivierung,
lokale Inhalte unverändert, bewusste Zustimmung/Ablehnung.
`scripts/check_device_data_browser.cjs`: Auswahl, Fehler, Wiederholung, Wechsel
zwischen Geräten, Orphan zu Zielgerät, Deutsch/Englisch und schmale Ansicht.
Web: `npm --prefix web run build`; Tests: `.venv/bin/pytest -q tests/test_device_data.py`.
Installierter Staging-Simulator: alle acht Prüfgruppen bestanden. Zusätzlich
realer Wechsel zwischen lokaler HTTPS-Instanz und Staging mit isoliertem Desktop,
neuen Schlüsseln beim Rückweg und erhaltenen lokalen Testdaten. Die persönliche
Altsicherung wurde auch nach Gerätewiderruf über eine lesende Recovery-Freigabe
erfolgreich geöffnet; die Prüffile konnte wiederhergestellt werden.
