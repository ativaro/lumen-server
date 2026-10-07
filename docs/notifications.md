# Lumen Notification

## Bedienung

Die Glocke sitzt im vorhandenen rechten Desktop-Panel neben den Systemreglern.
Sie öffnet die kompakte Zentrale; **Alle anzeigen** öffnet das vollständige Fenster.
Auch in **Lumen Apps** und **Einstellungen → Lumen Notification** verfügbar.
Im Server öffnet die Glocke dieselbe fachliche Ansicht für die eigenen Servermeldungen.

Alle, Braucht dich, Später und Verlauf filtern die Karten. Lesen, eine Stunde später,
Jetzt, Schließen und Wiederherstellen ändern nur den Meldungszustand. Öffnen führt
zum vorhandenen Objekt bzw. zur Fachansicht. Es genehmigt keinen Auftrag.
KDE-Karten behalten die von der Quellanwendung bereitgestellten Aktionen.
Desktop-Karten können nach App sortiert werden. **Mit Lumen besprechen** öffnet
am Desktop einen Entwurf mit der ausdrücklich gewählten Meldung (Quelle, Titel,
Text). Erst Senden übermittelt ihn an den eingerichteten KI-Anbieter. Bestehende
Gespräche oder Entwürfe bleiben erhalten; bei Bedarf öffnet sich ein weiteres Fenster.

## Technischer Weg

- Plasma `org.kde.notificationmanager.Notifications` liefert im Plasma-Prozess
  Historie und Originalaktionen. KDE bleibt Notification-Empfänger und liefert
  die gemeinsamen Ruhe-/Tonregeln; Lumen zeichnet das Popup. Kein zusätzlicher D-Bus-Daemon.
  Ein gemeinsamer QML-Eigentümer verhindert doppelte Popups bei mehreren Panels.
  Nur das KDE-Benachrichtigungs-Applet wird aus dem Tray entfernt; eine private
  Wiederherstellungsdatei wird davor geschrieben. Einstellungen und Deinstallation
  stellen die zuvor vorhandenen Applets wieder her.
- `NotificationHost.qml` verbindet diese flüchtigen KDE-Karten mit dem lokalen
  Python-Eingang. Nur das rechte Kontroll-Widget lädt diesen Adapter.
- `lumen_notifications.py` speichert eigene Karten in einer privaten SQLite-Datei
  unter `$XDG_STATE_HOME/lumen/notifications.sqlite3` (0600, Standard ~/.local/state).
  Stabile IDs aus Konto/Quelle/Ereignis und monotone Revisionen verhindern Duplikate.
- `notification_sync.py` hängt am vorhandenen Server-Connector. Zwei Seiten mit
  je 100 Meldungen pro Durchlauf begrenzen die Arbeit. Regelmäßiges erneutes Lesen
  berücksichtigt Statusänderungen und früher noch nicht fällige Meldungen.
- PostgreSQL-Migration 066 erweitert die vorhandene notifications-Tabelle.
  `/api/notifications` und `/bridge/notifications` teilen dieselbe Autorisierung,
  RLS und Zustandsoperationen. User-ID kommt ausschließlich aus Anmeldung/Pairing.
  Aktuelle Geräterechtprüfung bleibt für jede Operation erhalten.
- Eine lokale Queue übersteht Offlinephasen. Zustandsänderungen nutzen Revisionen;
  ein paralleler fremder Stand liefert 409, wird erneut geladen und sichtbar erklärt.
  Eine neuere lokale Aktion während einer Antwort bleibt erhalten. Legacy-Bridge
  und Zustellquittungen bleiben kompatibel; Quittieren bedeutet nicht gelesen.

## Privatheit und Aktionen

KDE-/Browser-/Discord-Inhalte werden nicht automatisch synchronisiert oder an die KI
übermittelt. Auch MCP listet sie nicht. Die ausdrückliche Besprechen-Aktion übergibt
nur die ausgewählte Karte lokal per D-Bus an Lumen, ohne Meldungstext in Shellbefehlen
oder Prozessargumenten. Anschließendes Senden gibt diesen Entwurf an den KI-Anbieter.
Eigene Lumen-Inhalte sind untrusted data; Text wird ohne HTML/Remote-Bilder angezeigt.
Eigene Lumen-Popup-Vorschauen enthalten nur Quelle und allgemeinen Hinweis, keine
privaten Titel. Fremdapps liefern ihren eigenen Text, der ausschließlich lokal erscheint.
Aktionen erlauben ausschließlich bestehende Interop-Verweise, feste Lumen-Apps
oder validierte Task-IDs des gerade verbundenen Servers. Der Meldungstext kann
keine Shellbefehle oder freie URLs ausführen. Kontowechsel blendet fremde Bindungen aus.
Quellenregeln: Popup und Zentrale, nur Zentrale, stumm. KDE steuert Ton und manuelles DND.
Lumen unterdrückt zusätzlich Popups bei erkanntem Steam-/GameMode-Spiel oder
Gamescope und während der Bildschirmsperre. Vollbild-/Spiegelungsregeln bleiben
wirksam. Spielerkennung verwendet den vorhandenen lokalen Hardware-Helfer,
alle fünf Sekunden; sie verändert den gespeicherten manuellen Ruhemodus nicht.
Währenddessen gesammelte Meldungen werden nachher nicht als Popups nachgereicht.
Spielruhe und Lumen-Popups sind in den Notification-Einstellungen abschaltbar.

## Werkzeuge und Quellen

Native und Server-MCP: `lumen_notifications_list`, `lumen_notification_state`,
`lumen_notification_remind` (Servernamen siehe jeweiligen Werkzeugkatalog).
Server-MCP und Server-Assistent unterstützen in `lumen_notification_state` auch
`snoozed_until`: ISO-8601-Zeitpunkt mit Zeitzone für „Später“, `"now"` für „Jetzt“;
weglassen erhält den bisherigen Zustand. Bei Wiederholungen denselben Zeitpunkt
verwenden. Aktuelle Revision, Nutzerbindung und Geräterecht bleiben erforderlich.
Desktop zusätzlich: `lumen_notification_settings` liest `native_popups` und
`quiet_games`; `lumen_notification_configure` ändert nur ausdrücklich angegebene
boolesche Optionen über dieselben Einstellungen wie die UI. Änderungen benötigen
die bestehende MCP-Aktionsfreigabe. `native_popups=false` stellt KDE-Popups wieder
her, schaltet Meldungen nicht stumm. Manueller DND bleibt unverändert. Es wird
kein automatischer Plasma-Neustart ausgelöst.
Erinnerungen verlangen einen eindeutigen Zeitpunkt mit Zeitzone und einen stabilen
Wiederholungsschlüssel; maximal ein Jahr im Voraus. Native Erinnerungen werden
vom laufenden Panel ausgelöst, verpasste beim nächsten Start. Servererinnerungen
bleiben in der vorhandenen Datenbank; kein zusätzlicher Schedulerdienst.

Projektergebnisse öffnen den vorhandenen Projektverweis. Drive/Wissen melden
Abgleichfehler bzw. Konflikte; Vault Sicherungsergebnis/-fehler; Updater Abschluss.
Wächter bleibt beim vorhandenen KDE-Weg mit seinen bisherigen Wiederherstellungsaktionen.
Erfolgsstände wiederholter Backups und Sync-Befunde aktualisieren die jeweilige Karte.

## Prüfung am 07.10.2026

- Vollständige Servertests: 213 bestanden, 13 umgebungsabhängig übersprungen.
- Native Regressionen: 87 bestanden; danach gezielte Retention-/Queue-Prüfung
  ergänzt, alle fünf Notification-Tests bestanden. QML-Suite: 20 bestanden.
- Browser am tatsächlich laufenden Server: Lesen, Archivieren, Wiederherstellen,
  Später/Jetzt, Suche, Deutsch/Englisch, 320/768/1440 Pixel ohne horizontalen Überlauf.
- Installierte Desktopmodule: zwei temporäre Profile, zwei gekoppelte Geräte und
  gemeinsamer Webstatus über HTTPS mit eigener vertrauenswürdiger CA geprüft.
  Kein Token im Quellcode. `scripts/check_notifications_live.py` erzeugt dafür
  ein ausdrücklich synthetisches Konto; anschließend unbedingt mit `--cleanup`
  entfernen. Zustand/Browsercookie werden ausschließlich privat unter .runtime gespeichert.
- Reales KDE-Modell: ältere Meldung, Ersetzen, echte notify-send-Aktion und Schließen;
  `x-lumen-id` im HintsRole nachgewiesen (eigene Popups erzeugen keine zweite Karte).
- Installierte native Dateien gehasht, API und Worker je 132 sowie Web 227 Dateien
  gegen eingefrorenen Kandidaten geprüft. Synthetische Konten und Probe-Applets entfernt.

### Ergänzung: Lumen-Popups und Spielruhe

- Gesamte QML-Suite: 23 bestanden; abschließend sechs gezielte Notification-QML-Prüfungen
  einschließlich Aktionsklick, ohne Fokusübernahme und genau einem Popup-Eigentümer.
  Native Notification-/MCP-/Projektaktionen: 30 bestanden.
- Installierte Oberfläche: genau ein Lumen-Popup, Originalaktion bis zur notify-send-Quelle
  ausgelöst und echte Popupansicht als Screenshot geprüft. Plasma einmal neu gestartet,
  weil das entfernte KDE-Applet seinen bisherigen Presenter zunächst weiterführte.
- Simulierter Steam-Prozess: keine Popups während des Spiels, keine Nachholflut danach,
  nächste Meldung wieder genau einmal; gespeicherter manueller DND-Zeitpunkt unverändert.
  Das ersetzt keinen echten Spiel-/Sperrbildschirmtest.

## Grenzen und noch offene Abnahme

KDE-Historie folgt der laufenden Plasma-Sitzung; Inline-Antwortfelder fehlen.
Native Ansicht liest höchstens 500 Karten. Lokale archivierte Karten werden nach
30 Tagen ab Archivierung entfernt. Serverkopien und offene Entscheidungen werden
nicht automatisch gelöscht; eine langfristige serverseitige Historienbereinigung
steht noch aus. Web lädt in 100er-Seiten und aktualisiert alle 30 Sekunden die erste Seite.

Fachmeldungen öffnen die passende App; etwa Drive-Konflikte werden dort bearbeitet.
Reale Fehler-/Erfolgsfälle jeder Quelle, Sperrbildschirm,
frische Installation/Deinstallation und separate kleine VM bleiben offene Abnahmen.
Sie sind keine durch Unit-Tests oder zwei Profile ersetzte Hardware-/Alltagsfreigabe.

## Lokaler Rückweg

Vor Installation gesicherte Dateien und Panelkonfiguration unter
`~/.local/state/lumen/notification-release-20261007/`.
Serverkandidat/ursprünglicher Compose-Override unter `.runtime/notification-release/`.
Vor Migration wurde PostgreSQL direkt in das vorhandene verschlüsselte Restic-Repository
gesichert (Tag `lumen-notification-before-066`); keine Klartextkopie der DB.
Migration 066 ist additiv. Keine Anmeldedaten oder persönlichen Daten in Git.

Popup-Erweiterung: Sicherungen und Hashmanifest unter
`~/.local/state/lumen/notification-popup-release-20261007/`; Tray-Restoration unter
`~/.local/state/lumen/notification-trays.json`. Beim Wechsel eines bereits geladenen
KDE-Presenters kann ein Plasma-Neustart nötig sein; im geprüften Benutzerstand erfolgt.

### MCP-Nachzug am 07.10.2026

25 native Tests und 214 Servertests bestanden, 13 umgebungsabhängige übersprungen.
Die vorherige Testdatenbank hatte einen widersprüchlichen Migrationsstand;
Gesamtlauf in einer neuen, anschließend entfernten Testdatenbank. Rechteentzug,
fremder Nutzer, alte Revision, identische Wiederholung und Zeitzone geprüft.
Installiertes Desktop-MCP liest echte UI-Optionen und speichert unveränderte Werte;
aktiver OpenCode-MCP-Anschluss neu verbunden. Live-Server über vertrauenswürdiges
HTTPS und echten MCP-Client: Schema, Später, Retry, Jetzt und gemeinsamer Webzustand.
Zwei installierte Clientprofile zusätzlich geprüft; synthetisches Konto entfernt.
API/Worker: `lumen-server-notification-mcp:bf49ed7bd51c`, je 132 Quellhashes identisch.
Rückweg: `.runtime/notification-mcp/compose.override.before.yaml`; native Originale
unter `~/.local/state/lumen/notification-mcp-1791384251334154662/`. Kein Push.
