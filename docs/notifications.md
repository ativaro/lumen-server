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

Die im Folgenden genannten QML-/Python-Module für Panel, KDE und lokale Queue
liegen im zugehörigen Lumen-Desktop-Repository. In diesem Server-Repository
liegen API, Datenbank, Zustellung und serverseitige Aktionsauflösung.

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
`lumen_notifications_list` liefert die neuesten Meldungen zuerst, 100 je Seite;
`next` als `after` blättert zu älteren.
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
  Kein Token im Quellcode. Das frühere Live-Skript lief gegen den Python-Server und
  ist seit R26 entfernt; angemeldete Prüfungen laufen mit dem synthetischen
  Simulator-Konto über die Release-Prüfwege des Betreibers.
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

## Historischer lokaler Rückweg vom 07.10.2026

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

## Gemeinsamer Kommunikationseingang (23.10.2026)

Server, Desktop und Mobile unterscheiden Ergebnis, Rückfrage, Entscheidung,
Vorschlag und Problem; allgemeine Meldungen und Erinnerungen bleiben erhalten.
Gelesen ist unabhängig von Erledigt. Eine Zustandsänderung beendet keinen Auftrag
und führt keine Dienstaktion aus. Entscheidungen brauchen die konkrete Freigabe;
Ergebnisse lassen sich öffnen, Rückfragen beantworten und Probleme untersuchen.
Bei unverändertem Inhalt bleibt dieselbe Vorfallkarte still. Eine relevante Änderung
aktualisiert diese Karte und öffnet sie wieder. Pro Werkzeugaufruf entsteht keine Karte.

`rust/src/notifications.rs` besitzt das Modell, revisionsgebundene Zustände und die
bestehenden Bridge-/MCP-Schnittstellen. `notification_actions.py` setzt Antworten
über `jobs.submit` im ursprünglichen Gespräch fort. Ein Wiederholungsschlüssel
verhindert doppelte Antworten. Die ausgewählte Meldung wird als Inhalt behandelt;
öffnen oder einen Entwurf vorbereiten sendet noch keine Anfrage an ein Modell.

Dienstfreigaben verwenden ausschließlich die bestehenden `service_access`-Operationen:
Die Vorschau zeigt Dienst, konkrete Methode/Pfad, bereinigten Inhalt und Gültigkeit.
Nur eine ausdrückliche Bestätigung führt die genau diese Anfrage aus. Eigentümer,
Gerätefähigkeiten, Dienstrevision, Entsperrung, Ablauf und Auftragsgeneration werden
frisch geprüft. Unklare Schreibausgänge werden als Problem angezeigt und nicht
automatisch wiederholt. Keine Meldung kann eine freie URL oder Shellaktion ausführen.
Die Referenz erlaubt nur bekannte Domänen und UUIDs. Der Rückweg prüft die jeweiligen
ursprünglichen Zugriffsrechte erneut. Gelöschte oder entzogene Inhalte liefern einen
sichtbaren Fehler; eine Meldung erweitert keine Freigabe.

`GET /api/notifications/feed` filtert und durchsucht alle eigenen Meldungen auf dem
Server, mit stabilen Zeit-/ID-Cursorn und Seiten zu 100 Einträgen. Die bisherigen
ID-Seiten bleiben für ältere Clients bestehen. Die Desktop-Bridge übernimmt auch
geänderten Inhalt älterer Karten und überschreibt keine ausstehenden lokalen Klicks.
Erledigt/Wiederöffnen werden wie Lesen revisionsgebunden synchronisiert. Ein älterer
Server ohne diesen Zustand wird als solcher angezeigt, ohne einen falschen Abschluss
zu speichern. KDE-Fremdmeldungen und deren Aktionen bleiben ausschließlich lokal.

`notification_delivery.py` verwendet die vorhandene Push-Infrastruktur: je Meldungstyp
nur Lumen, zeitnah oder tägliche Zusammenfassung, dazu Zeitzone und die eine Ruhezeit. In ihr
warten Meldungen, Push und Inbox-Hinweise bis zu ihrem Ende; geplante Routinen und Ereignisse
laufen zu ihrer Zeit, nur ihre Meldung wartet. Ausnahme: Ein von Lumen selbst gesetztes Wecken
(`lumen_wake`) startet in der Ruhezeit nicht, sondern danach; ein externes Ereignis dafür wartet bis dahin. Standard ist nur Lumen. Ohne gespeicherte Zustellung gilt UTC; die Weboberfläche speichert dann einmal die Zeitzone des Browsers
(`web/src/sync-preferences.tsx`), damit Zeiten in Mitteilungen („Offen bis …“) wie die Kopfzeile lauten, und rührt gespeicherte Einstellungen nie an. Vorhandene proaktive Push-Freigaben bleiben erhalten, bis eine ausdrückliche
neue Zustellungswahl sie ersetzt. Die alten und neuen Einstellwege widersprechen sich
nicht. Eine spätere Aktivierung versendet keine gesamte Historie. Gleiche Digest-Fenster
werden zusammengefasst; gelesene, erledigte, archivierte, aufgeschobene und abgelaufene
Meldungen werden unmittelbar vor Zustellung erneut geprüft.

Push braucht zusätzlich eine aktuelle Gerätefreigabe, Sitzungsbindung und eine explizite
OS-/App-Registrierung. Er enthält den Satz „Neue Mitteilungen warten auf dich“, die Zahl der
ungelesenen Mitteilungen für das Symbol der App (dieselbe Zählung wie `/api/notifications/count`,
für alle Geräte einer Person gleich, 0 leert das Symbol), Meldungs-ID und die öffentliche
Server-Origin, keinen privaten Titel und keinen Inhalt. Nur bei einer Mitteilung über eine
Chat-Nachricht oder eine Besprechung steht statt des Satzes ein Name: der Name des Chats (Gruppe) oder der anderen Person (Zweiergespräch), bei
einer Besprechung die Person, die sie gestartet oder angesetzt hat (auch in einer Gruppe); der
Chatname ist der, den der Chat jetzt hat. Nachrichtentext, Vorschau und Dateinamen gehen nie an Apple,
Namen werden auf höchstens 60 Zeichen gekürzt. Im Digest und nach einem Chat, den die Person
verlassen hat, steht wieder der feste Satz. Der Anruf an ein iPhone mit VoIP-Kennung (PushKit)
und der Tresor-Push tragen keine Zahl. Mobile öffnet eine
Meldung nur am bereits gekoppelten passenden Server und lädt sie authentifiziert neu.
Jeder Hinweis, auch der des Tresors, kommt mit dem Standardton (`sound: default`); ob er
klingt, entscheiden die Mitteilungseinstellungen des iPhones.
Vault-Push behält seine zusätzliche Vault-Fähigkeit und seine eigenen Freigaben.
Desktop beachtet weiter KDE-DND, Sperrbildschirm, Spiele, Vollbild, Spiegelung und
Quellregeln. Zustellung und Ruhezeit im Server betreffen zusätzliche Handy-Hinweise.

**Die Antwort meldet sich dort, wo gefragt wurde.** Am Ende eines Laufs (`taskexec.rs`,
`answered`; auch am Ende eines Code-Beitrags) entsteht in derselben Transaktion wie die Antwort
eine gewöhnliche Mitteilung der Art `result` („Die Antwort steht im Gespräch.“, Titel =
Auftragstitel, Verweis auf den Auftrag, Schlüssel `task-result:{id}`), wenn die Person den Auftrag
(`assistant`, `tasks.asked`) von einem Gerät gestellt hat, das Hinweise empfangen kann
(`lumen_mobile_notification_recipients`). Keine zusätzliche Mitteilung gibt es für Wecken,
Routinen, Teilaufträge, stille Läufe, den Browser und für einen Lauf, der selbst etwas mit
`lumen_notification_send` gemeldet hat. Zustellungswahl und Ruhezeit gelten unverändert; wie
jeder Hinweis geht er an alle berechtigten Geräte der Person.

Neue Assistenten-/MCP-Funktion `lumen_notification_send`: gewünschte Hintergrundergebnisse,
benötigte Rückfragen, Vorschläge und Probleme. Entscheidungen werden ausschließlich aus
einer echten ausstehenden Aktion erzeugt. Der Assistent darf weder eine Freigabe erfinden
noch normale Gesprächsantworten oder einzelne Werkzeugschritte als Meldungen wiederholen.
Native MCP-Aktionsfreigaben bleiben erforderlich. Native Meldungen können über die
bestehende gekoppelte Server-Werkzeugauswahl mit ihrem Server-Auftragskontext entstehen.
Interne Assistentenmeldungen prüfen den aktiven Auftrag einschließlich Generation,
Lease, App-Provenienz und aktueller Gerätefreigaben in derselben Schreibtransaktion;
sie verwenden keinen Browser-Lesecookie als Ausführungsnachweis. Der Mitteilungsweg
ist Lumens eigener Posteingang. Handy-Push benötigt zusätzlich die Registrierung
des iPhones und passende Zustellregeln; eine angelegte Meldung bestätigt keine Anzeige.
Das Werkzeug meldet `eligible_mobile_devices` ohne Gerätekennungen oder Push-Tokens
zurück. Null bedeutet, dass aktuell kein berechtigtes Handy für Push registriert ist;
`push_pending` ist lediglich die vorgemerkte Zustellung, keine Empfangsbestätigung.
`delivery_mode` nennt, wie dieser Hinweis wirklich zugestellt wird (`inbox`, `immediate`
oder `digest`), und ist dieselbe Angabe wie `push_mode` des gespeicherten Hinweises (Migration 270;
ältere Zeilen ohne Push stehen noch als `immediate`, `push_pending` sagt dort die Wahrheit). Für einen
Hinweis, den niemand erbeten hat (ein Lauf ohne Zuschauer), gilt, wo die Person für die Art keine
eigene Regel gewählt hat, der Schalter „auch aufs Handy“; die Einstellung selbst verändert das
Werkzeug nicht.

Besitz und Rechte laufen über `data_owner`; Migration 145 erhält Besitzer, Daten
und Rechte. Der native CLI-Parser führt zudem noch den alten
`--open-page workplace`-Wert; die Notification-Änderung verwendet ihn nicht.
