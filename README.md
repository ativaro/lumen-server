# Lumen Server

Lumen im Browser: kontogebundene Apps, Projekte für ausgewählte Materialien, Gespräche und Aufgaben, ein verschlüsseltes Sicherungsziel und dauerhafte Aufträge. Herkunft, Prüfungen und Grenzen der jeweiligen Auslieferung stehen in [PUBLICATION.md](PUBLICATION.md).

## Starten

Für neue Installationen gibt es ein [fertiges Containerpaket mit geschützter Einrichtung im Browser](deploy/container/README.md). Der Linux-Zielhost benötigt Docker mit Compose und eine Shell; Python, Node und ein Quellcode-Build entfallen. Das Paket bindet feste Image-Digests und legt private Schlüssel und Daten nur einmal an. Zugang zum privaten Image-Registry ist erforderlich; eine öffentliche Veröffentlichung ist damit nicht verbunden.

Der folgende Quellcode-Weg bleibt für Entwicklung und bestehende Installationen bestehen.

Voraussetzungen: Linux, Docker Engine mit Compose, Python 3, ausgehender HTTPS-Zugriff beim Build. Die Images werden lokal gebaut; ein vorhandenes Desktop-OpenCode wird nicht benötigt.

Im geklonten privaten Repository:

```sh
./install.sh
```

Danach [https://localhost:18443](https://localhost:18443) öffnen. Der einmalige Einrichtungsschlüssel steht lokal in `.env` unter `LUMEN_SETUP_TOKEN`. Die Datei bleibt privat und wird nicht eingecheckt. Im Browser ein eigenes Konto mit einer langen Passphrase anlegen. Weitere Personen werden eingeladen und erhalten eigene Konten mit getrennten persönlichen Inhalten.

Für einen eigenen Host mit öffentlichem DNS und erreichbarem Port 443:

```sh
./install.sh --origin https://lumen.example.org --bind 0.0.0.0 --email admin@example.org
```

Compose verbindet Caddy und API über ein eigenes internes Proxy-Netz
(`172.30.94.0/29`). Nur Caddy (`172.30.94.2`) darf die Besucher-IP weiterreichen;
der API-Port wird nicht am Host veröffentlicht. Dadurch bleiben Anmelde-Limits
pro Besucher getrennt. Bei einer Netz-Kollision müssen Subnetz, beide festen
Adressen und `FORWARDED_ALLOW_IPS` gemeinsam in einem Compose-Override angepasst
werden. Andere Reverse-Proxys müssen ihre eigene vertrauenswürdige Adresse setzen.

Der Installer behält eine bestehende `.env` bei. Hoständerungen dort vornehmen, danach `docker compose up -d`. Die Standardinstallation verwendet eine lokale Zertifizierungsstelle: Sie muss auf den Clients vertraut werden. Zertifikat exportieren:

```sh
docker compose exec -T web cat /data/caddy/pki/authorities/local/root.crt > lumen-server-ca.crt
```

Für den lokalen Chromium-Browser unter Linux das Zertifikat einmalig im eigenen Benutzerprofil vertrauen:

```sh
python3 deploy/trust_local.py
```

Das behebt `ERR_CERT_AUTHORITY_INVALID`, ohne die TLS-Prüfung auszuschalten. Benötigt `certutil` (CachyOS/Arch: `nss`, Debian/Ubuntu: `libnss3-tools`). Danach die Seite neu laden; ein bereits laufender Browser kann einen vollständigen Neustart benötigen. Es wird ausschließlich die öffentliche CA dieser lokalen Docker-Installation importiert, kein privater Schlüssel und keine systemweite Einstellung.

Ein öffentlicher Download-Einzeiler wird erst mit einem erreichbaren privaten Release bzw. einer ausdrücklich freigegebenen Veröffentlichung ergänzt. Ein erfundener GitHub-Download ist hier bewusst nicht dokumentiert.

## Was funktioniert

- Lumen Mobile erhält [gezielte Live-Aktualisierungen](docs/mobile-live-updates.md) über die bestehende HTTPS-Verbindung. Vorbereitete Photos-Vorschauen unterstützen [private, weiterhin authentifizierte Bildvalidierung](docs/mobile-photo-cache.md); Browserbilder behalten `no-store`.
- Einrichtung, Einladungen, persönliche Konten und ressourcengebundene Lese-/Bearbeitungsrechte; Argon2-Passphrasen, optionale TOTP-Anmeldung und einmalige Recovery-Codes.
- Lumen Home, Notes mit [Sammlungen und ausdrücklicher KI-Freigabe pro Notiz](docs/wissen.md), konfliktgeschütztem Desktop-Notizabgleich und getrennten Erinnerungen; Lumen Drive mit Upload, Bildvorschau und Download; kontoweite Suche über aktuell berechtigte Inhalte, ohne globale Projektwahl.
- **Lumen Vault im Browser:** persönliche und gemeinsame Tresore, Passwörter/Tokens/Notizen, Rollen und verschlüsselter Abgleich. Passkeys mit Geräte-PIN, Fingerabdruck oder Face ID auf unterstützten Geräten. Entschlüsselung bleibt im Browser. [Bedienung und Grenzen](docs/vault-web.md).
- Nativer Vault: verschlüsselter KDBX-Austausch mit eigenen Gerätefreigaben, optionalem Hintergrundtransport bei gesperrtem Tresor und lokalem Zusammenführen nach dem Entsperren. [Desktop-Abgleich](docs/vault-sync.md).
- Aufträge in PostgreSQL/Procrastinate, unabhängiger Worker, Abbruch und persistente Ergebnisse mit Markdown/Tabellen. Ein lokaler Notizbericht funktioniert ohne Modellkonto.
- OpenCode 1.18.34 mit MCP-SDK-Sicherheitsupdate 1.32.0 im Hintergrund, kontogebundene Konfiguration und getrennte Gesprächssitzungen. Eigene Anbieterschlüssel werden verschlüsselt gespeichert. Bestätigte Erinnerungen und explizit gewählte, für Lumen freigegebene Notizen dürfen in den Modellkontext.
- Heartbeat, Cron-Zeitpläne mit Zeitzone, Datei-/Notizereignisse, Ruhezeiten und maximal 24 automatische Läufe pro Person/Tag. Unveränderte Berichte werden nicht erneut gemeldet.
- Widerrufbare Gerätezugänge, echter MCP-Endpunkt, private Serveraufträge, begrenzte Desktop-Übergaben und bestätigte Erinnerungen mit Wiederabgleich nach Offlinezeiten.
- Getrennte Sicherungsschlüssel und append-only Restic-Ziele. Sicherungen werden am Desktop verschlüsselt; vollständige Wiederherstellung wurde bytegleich geprüft.

## Wichtige Grenzen dieses Stands

- Projekte, Lumen Compose, PDF-Reader und Inbox (IMAP/SMTP/CalDAV) sind nutzbar; [Verfügbarkeit und Grenzen](docs/apps.md). Meeting/Radio bietet Browseraufnahme, Upload, lokale Transkription und Hörskripte. Lokale Vertonung und ein ausdrücklich gestarteter Sprachdialog sind vorhanden; PDF-Layoutübersetzung/OCR bleibt offen. Haushalt verwaltet Verträge, Geräte, Belege und Fristen. Lumen System kann nach lokaler Bestätigung gestartet werden; das ist noch keine vollständige Fernbedienung.
- KI arbeitet mit ausdrücklich ausgewähltem Kontext. Dienst-Schreiboperationen und Inbox-Änderungen benötigen eine unveränderliche Browserfreigabe. Beliebige Shellbefehle oder Desktop-Anweisungen sind nicht freigegeben.
- Echte lokale Inferenz, Berichte, semantische Routinen und native Desktop-Übergaben wurden mit Qwen3-1.7B geprüft. Das ist keine Verfügbarkeitsgarantie für kostenlose Zen-Modelle; der Wizard prüft den gewählten Anbieter. Der Live-Modellpfad für mehrstufige Dienstoperationen bleibt gesondert zu qualifizieren.
- API/PostgreSQL-RLS und isolierte Engine-Profile trennen Benutzer. Der Engine-Prozess benötigt Landlock ABI 9+ und seccomp; ohne diese Grenzen scheitert er geschlossen. Beliebige fremde Agentenprogramme bleiben außerhalb des unterstützten Umfangs.
- Lumen Drive bietet versionierte Uploads und freigegebene serverseitige Verzeichnisse. Der Server erhält durch Pairing keinen allgemeinen Zugriff auf Desktop-Dateien. Ausgewählte Referenzen, bestätigte Kopien und Ergebnisdateien nutzen den geprüften Übergabeweg.
- Keine automatische Retention/Prune über normale Backup-Zugänge; dort sind Löschen und Überschreiben absichtlich gesperrt. Standardlimit je Geräte-Repository: 100 GiB, konfigurierbar über `LUMEN_BACKUP_QUOTA_BYTES`.

## Desktop verbinden und sichern

1. Im Server **Geräte → Gerät hinzufügen** wählen, einen Namen eingeben und die Verbindungsanfrage erstellen.
2. **In Lumen Desktop öffnen** wählen und das Öffnen im Browser zulassen. Für einen anderen Desktop den Verbindungslink dorthin kopieren.
3. Im nativen Dialog Serveradresse, Konto und Rechte prüfen, anschließend **Verbinden** wählen. **Ablehnen** erstellt keinen Zugang.

Die Anfrage gilt fünf Minuten und ist einmalig. Erst nach der Bestätigung erhält der Desktop seine privaten Geräte- und Sicherungsschlüssel. Der Abgleich startet als Benutzer-Hintergrunddienst und bleibt nach dem Schließen des Fensters aktiv. Ein Widerruf unter **Geräte → Verbindung → Verbindung trennen** beendet den Abgleich beim nächsten Kontakt (normalerweise innerhalb von 30 Sekunden).

Der native Verbindungsdialog wird im Desktop-Repository mitgeliefert. Bei einer älteren Benutzerinstallation kann die Komponente ohne vollständiges Desktop-Update nachinstalliert werden:

```sh
python3 desktop/install.py
```

Dies installiert den `lumen-server://`-Handler und den noch nicht aktivierten Benutzer-Dienst. Die Komponente nutzt die bestehende PySide6-Laufzeit und das gewählte Lumen-Design. Der ältere CLI-Connector bleibt für automatisierte Installationen verfügbar.

Der Connector öffnet keinen eingehenden Port. Er spiegelt bestätigte Erinnerungen separat nach `~/.config/lumen-server/memory.sqlite3`. `watch` gleicht alle 30 Sekunden ab und meldet neue Berichte über Desktop-Benachrichtigungen. Persönliche Notizen werden getrennt vom Gedächtnis synchronisiert. Der Abgleich benötigt die Gerätefähigkeit **Notizen synchronisieren** und eine gültige Kontoverbindung in **Lumen Notes**. Vorhandene Freigaben, Konflikte und lokale Entwürfe bleiben erhalten. [Ablauf und Grenzen](docs/note-sync.md).

MCP-Konfiguration privat erzeugen:

```sh
python3 desktop/lumen_connect.py mcp-config
```

Die erzeugte `opencode-mcp.json` enthält den Bearer-Schlüssel und darf nicht ins Git oder in Chat-Prompts. Endpunkt: `https://DEIN-SERVER/mcp/`. Unterstützt werden Status, Synchronisierung, Auftrag erstellen/lesen und Desktop-Ergebnis zurückmelden. Das Pairing verwendet explizite Gerätezugänge, noch keinen allgemeinen OAuth-Registrierungsdienst für fremde MCP-Clients.

Restic lokal installieren und dann:

```sh
python3 desktop/lumen_connect.py backup-init
python3 desktop/lumen_connect.py backup ~/Documents
python3 desktop/lumen_connect.py snapshots
python3 desktop/lumen_connect.py check
python3 desktop/lumen_connect.py restore latest ~/Lumen-Wiederherstellung
```

`backup.key` separat sicher verwahren. Ohne diesen lokalen Schlüssel ist eine Entschlüsselung auch durch den Server nicht möglich. Für eine Wiederherstellung auf einem anderen Rechner werden Repository-Adresse, Sicherungszugang, vertrautes TLS-Zertifikat und `backup.key` benötigt. Das Wiederherstellungsziel muss leer sein. Eine Meldung „letzte Sicherung“ ist ein Gerätebericht, kein serverseitiger Beweis der Entschlüsselbarkeit. `check --read-data` und eine echte Restore-Probe bleiben die verlässliche Prüfung.

Für laufende Lumen-Datenbanken derzeit den vorhandenen Desktop-Export/Sicherungsmechanismus verwenden und dessen konsistente Exporte sichern. Der Connector ersetzt noch nicht dessen SQLite-Flush-/KDBX-Exportlogik.

## Betrieb und Entwicklung

[Installations-/Betriebshinweise](deploy/README.md), [Sicherheitsgrenzen](SECURITY.md), [Prüfprotokoll](docs/verification.md), [Funktionsumfang](CAPABILITIES.md).

```sh
docker compose ps
docker compose logs --tail 80 api worker
docker compose up -d --build
```

UI: React/TypeScript/Vite/DM Sans; API: FastAPI/Python; PostgreSQL 18 mit SQL-Migrationen und RLS; Procrastinate-Worker; OpenCode; Caddy; rest-server. Keine Desktop-Fenster werden per VNC eingebettet.

Die [Lumen-EULA](LICENSE) gilt für Lumen-eigene Bestandteile. Abhängigkeiten behalten ihre [eigenen Lizenzen und Hinweise](THIRD_PARTY_NOTICES.md). Persönliche Daten, Tokens, `.env`, Container-Volumes und lokale Laufzeitdaten gehören nicht in Git.

### Übersicht

Die Übersicht nutzt das Lumen-Petrol-Design mit oberer Navigation, App-Katalog,
Auftragsverlauf, Geräten, Sicherungsstatus und Live-CPU/RAM-Werten des Linux-Hosts.
Der Verlauf entsteht während die Seite offen ist (maximal fünf Minuten).
Sicherungen zeigen bestätigte Geräte, keine geschätzte Speicherbelegung.
Inbox, Lumen Compose, Projekte und Reader sind im App-Katalog verfügbar.
Ausgewählte Dateikontexte und Ergebnisartefakte sind integriert. Meeting bietet eine bewusste Browseraufnahme; Der Mikrofonknopf bietet Diktat oder einen ausdrücklich gestarteten Sprachdialog mit lokaler Erkennung und Vertonung.
Routinen und Projekte findest du unter Apps. Drive, Photos, Notes und andere
persönliche Apps gehören zum Konto; sie benötigen keine Projektwahl. Projekte
verknüpfen ausdrücklich ausgewählte Materialien, Gespräche und Aufgaben, ohne
deren Eigentum oder Freigaben zu ändern. Enter sendet, Shift+Enter fügt eine neue
Zeile ein. Bestandsmigration und Übergänge: [Account-Vertrag](docs/account-resources.md).


### KI einrichten – ohne OpenCode-Konfigurationsdatei

In **Einstellungen → Deine KI für Lumen** entweder **Kostenlos starten** wählen
oder **Eigenen Anbieter verbinden → Anbieter wählen → API-Schlüssel einfügen →
Auswahl übernehmen und testen**. OpenCode ist im Server-Image enthalten. Das Modell wird
anhand des aktuellen Katalogs automatisch gewählt; bei Ollama Cloud ist die
API-Adresse schon hinterlegt. Die Modellauswahl und der Übernehmen-Button sind
direkt sichtbar; unter **Erweitert** liegen die eigenen Anbindungen.
Die Modellliste wird beim Öffnen geladen und lässt sich
über **Modelle laden** für den gewählten Anbieter aktualisieren. Die Auswahl
ändert die gespeicherte Verbindung erst nach **Auswahl übernehmen und testen**. Auch nach dem Speichern bleiben
die weiteren Modelle auswählbar. Bei
fehlender Modellliste ist **Modell-ID manuell eingeben** verfügbar.

Eine kurze Testanfrage ohne persönliche Inhalte muss tatsächlich beantwortet
werden, bevor die verschlüsselte Konfiguration ersetzt wird. Bei eigenem Zugang
gelten dessen Anbieterpreise. Der Gratis-Modus berücksichtigt ausschließlich
als kostenlos ausgewiesene OpenCode-Modelle; deren Verfügbarkeit ist nicht
garantiert. Schlüssel werden nur bei identischem Anbieter **und** identischer
Adresse beibehalten. Eigene HTTPS-Adressen bleiben auf die administrativ gesetzte
`LUMEN_PROVIDER_ORIGINS`-Liste beschränkt. Für kompatible APIs wird `/models`
verwendet; alternativ kann das Modell unter Erweitert eingetragen werden.

Die Prüfung läuft in einem separaten OpenCode-Kontext und lädt keine persönlichen
Dokumente. Pro API-Prozess läuft höchstens eine Einrichtung gleichzeitig.
Quellen zur Anbindung: [OpenCode-Provider](https://dev.opencode.ai/docs/providers)
und [Ollama-Kompatibilität](https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx).

### Lumen Vault als Server-Sicherung

Nach dem Verbinden über **Geräte → Gerät hinzufügen** steht der Server in Lumen Vault
unter **Sicherungen → Sicherung einrichten → Lumen Server** zur Auswahl. Quellen
auswählen, den unabhängigen Sicherungsschlüssel aufbewahren und den ersten Lauf
starten. Erst nach erfolgreicher Wiederherstellungsprobe wird der gewählte
Zeitplan aktiviert. Der Server erhält nur verschlüsselte Restic-Daten.

Bestehende Sicherungen derselben Gerätekopplung lassen sich mit ihrem bisherigen
Schlüssel verbinden. Eine neue Gerätekopplung erhält ein anderes Repository.
Unter **Sicherungen → Wiederherstellen** lässt sich dem neuen Desktop für eine
Stunde lesender Zugriff auf die alte Sicherung geben. Im nativen Vault dieses
Wiederherstellungsziel wählen und den bisherigen Schlüssel lokal eingeben.
Der Server kann den Sicherungsschlüssel nicht ersetzen.

Die KI-Engine benötigt einen Linux-Kernel mit Landlock ABI ≥ 9 und libseccomp.
Details und geprüfte Grenzen: [Engine-Isolation](docs/engine-isolation.md).

Lokale Sprache: [Diktat und Aufnahme](docs/media-contract.md),
[Radio-Vertonung und RAM-Voraussetzungen](docs/voice-contract.md).


### Geräte-Arbeitsplatz

Unter **Geräte** wählst du links einen Desktop und siehst rechts seinen Zustand,
Systemwerte, Aktionen, Verlauf und Verbindungsrechte. **Gerät hinzufügen** erstellt
eine fünf Minuten gültige Anfrage mit einem Link zum nativen Bestätigungsdialog.
**Mehrere Geräte** enthält gemeinsame Diagnosen, Verwaltung und Zeitpläne.
Unter **Verlauf** entfernt das Papierkorb-Symbol fehlgeschlagene, abgelehnte und
abgelaufene Versuche aus der Ansicht.
Unter **Verbindung → Gerät entfernen** entfernt der Papierkorb den Geräteeintrag
selbst und beendet seinen Zugriff. Vorhandene Sicherungen bleiben unter
**Sicherungen** zur Wiederherstellung verfügbar.

Ab Connector 1.4 sind Systemabfragen standardmäßig aktiv. Ältere Verbindungen
ohne gespeicherte Entscheidung werden automatisch umgestellt. Unter
**Lumen Serververbindung → Automatische Systemabfragen** oder im Web unter
**Geräte → Verbindung** lassen sie sich jederzeit ausschalten. Eine gespeicherte
Deaktivierung bleibt auch nach Neustarts erhalten.
Wake-on-LAN wird direkt beim nicht erreichbaren Gerät eingerichtet/ausgelöst und
verwendet einen verbundenen Sender im selben LAN. Versand und Wiederverbindung
werden getrennt angezeigt. Details: [Systemabfragen](docs/device-diagnostics.md).

Unter **Einstellungen → Speicher** lassen sich die Klassen **Daten** und **Backups**
mit lokalen, NAS-/Festplatten- oder S3-Zielen verbinden. Bestehende Daten bleiben
ihrem Ziel zugeordnet. Einrichtung und Wiederherstellungsgrenzen: [Speicherklassen](docs/storage.md).


### Speicher auf kleinen Servern

Neue Tresorstände und Sicherungen benötigen ein geprüftes zusätzliches Datenvolume,
NAS oder S3-Ziel. **Vault → Speicher einrichten** führt durch die Aktivierung.
Die zusätzliche Dateiverschlüsselung ist pro Speicherziel standardmäßig aus und
lässt sich bewusst aktivieren. Vorhandene Dateien lassen sich unter
**Einstellungen → Speicher** geprüft übernehmen. Freiplatzreserve, Budgets und
begrenzte Parallelität schützen kleine VMs. Einrichtung, Schlüssel/Wiederherstellung
und Grenzen der Verschlüsselung: [Speicher](docs/storage.md).
