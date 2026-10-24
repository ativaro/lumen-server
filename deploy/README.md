# Lumen Server · Installation und Betrieb

## Neue private Containerinstallation

Beginne mit dem [privaten Installationsstart](../docs/private-install.md).
Der Einzeiler lädt ein festes geprüftes Paket und führt in die Webeinrichtung.
Docker/Compose müssen bereits laufen. Das Paket baut keine Quellen auf dem Zielhost.

Programme und dauerhafte Instanzdaten liegen getrennt. Der ausgegebene Starter
kennt das ausgewählte Datenverzeichnis und unterstützt `status`, `logs`, `stop`,
`start`, `link` und `certificate`. Bei Standardpfaden beispielsweise:

```sh
~/.local/share/lumen-server/lumen status
~/.local/share/lumen-server/lumen logs
```

[Adressen, Zertifikate und Containerbetrieb](container/README.md) erklären
lokales HTTPS, vorhandene Reverse-Proxys und optionale Speicherziele.

Das Containerpaket hat derzeit **keinen automatischen Updater und keinen
integrierten vollständigen Server-Restore**. Die nachfolgenden Quellcodewerkzeuge
arbeiten mit einem Git-Checkout und dessen Compose-Konfiguration; sie dürfen nicht
als geprüftes Upgradeverfahren für das neue Paket dargestellt werden. Vor einem
Versionswechsel braucht es eine zur konkreten Installation passende, getestete
Sicherung und Wiederherstellung. Gerätebackups im Menü **Sicherungen** sind davon
getrennt und ersetzen keine Sicherung der Serverdaten und Schlüssel.

## Entwicklung und bestehende Quellcodeinstallationen

Die folgenden Schritte gelten für das geklonte Quellprojekt mit seiner `.env`
und `compose.yaml`. `./install-source.sh` erzeugt `.env` mit Modus 0600 und baut
und startet die Compose-Dienste. `./install.sh --from-source` ist derselbe explizite
Entwicklerweg. Bestehende Schlüssel und Daten werden nicht ersetzt.

Standard ist HTTPS auf `127.0.0.1:18443`. Datenbank und Restic-Dienst haben keine
Host-Portfreigabe; der API-Eingang ist ausschließlich über Caddy erreichbar.
Für eine VM `--origin https://HOST:PORT --bind IP` angeben. Ohne `--email` erstellt
Caddy eine lokale CA. Nur deren **öffentliches** Root-Zertifikat auf Clients
vertrauen bzw. dem Connector per `--ca-file` übergeben. Niemals `root.key` verteilen.
Bei einer öffentlichen Domain `--email` für ACME verwenden; DNS und Port 443 müssen
passen. Ein Reverse-Proxy benötigt dieselbe kanonische `LUMEN_ORIGIN` und darf
keinen zweiten ungeschützten API-Eingang veröffentlichen.

## Einrichtung

1. Webadresse öffnen, Einrichtungsschlüssel aus `.env` verwenden und erstes Konto anlegen.
2. In Einstellungen einen zweiten Faktor einrichten; Recovery-Codes separat verwahren.
3. KI-Anbieter und Modell einstellen. Modell-ID hat die Form `anbieter/modell`. OpenCode wird beim Imagebau gepinnt und mit SHA-256 überprüft.
4. Weitere Benutzer einladen. Persönliche Inhalte bleiben kontogebunden; Materialien werden gezielt über Projekte und ihre Zugriffsrechte geteilt.
5. Geräte koppeln und eine Sicherung/Restore-Probe mit Testdaten durchführen.

Für Ollama Cloud: Anbieter-ID `ollama-cloud`, passende Modell-ID `ollama-cloud/MODELL`, Basis-URL `https://ollama.com/v1` und eigener API-Schlüssel. Weitere kompatible API-Ursprünge muss die Administration ausdrücklich mit `LUMEN_PROVIDER_ORIGINS` freigeben (kommagetrennte reine HTTPS-Ursprünge). Keine lokalen Metadaten-/Adminadressen freigeben.

## Host-Assistent für die Quellcodeinstallation

Der lokale Host-Assistent für diesen Quellcodeweg ist über **Lumen Server · Betrieb** nutzbar.
Einrichtung, VPS-Zugriff und signierte private Releases: [Host-Assistent](../docs/host-console.md).

## Quellcodeinstallation sichern und wiederherstellen

Compose-Volumes:

- `db-data`: Benutzer, verschlüsselte Providerkonfiguration, Notizen, Aufträge, Queue und Routinen.
- `app-data`: Uploads und getrennte Engine-Profile.
- `service-keys`: Schlüssel für verschlüsselte delegierte Dienstzugänge; ohne sie sind diese Zugänge nach einem Restore nicht entschlüsselbar.
- `backups`: bereits am Client verschlüsselte Restic-Repositories.
- `caddy-data` / `caddy-config`: TLS-Daten einschließlich gegebenenfalls privater lokaler CA.
- `.env`: Server-Schlüssel. Ohne ursprüngliches `LUMEN_SECRET_KEY` bleiben gespeicherte Providerkonfigurationen unlesbar.

Alle diese Bestandteile gehören in die **separat verschlüsselte Administratorsicherung**. Für einen konsistenten Export im Wartungsfenster alle Schreiber (`web`, `worker`, `api`, `rest`) stoppen; PostgreSQL bleibt für `pg_dump -U lumen -d lumen -Fc` verfügbar. Anschließend Volumes und `.env` sichern und die zuvor laufenden Dienste wieder starten. Nicht die aktive PostgreSQL-Datendirectory kopieren. Daten in externen Speicherzielen gehören zusätzlich in deren eigene geprüfte Sicherung; ein Export der lokalen Compose-Volumes erfasst sie nicht automatisch. Wiederherstellung zuerst auf einer getrennten Testinstanz prüfen; `.env` und privaten CA-Schlüssel nie in Tickets/Git hochladen.

Normale Gerätezugänge dürfen append-only Backups anlegen und lesen, aber keine vorhandenen Blöcke/Snapshots entfernen. Retention erfordert einen gesonderten administrativen Wartungsweg mit Prüfung; nicht einfach append-only abschalten. Das Standardlimit pro Geräte-Repository beträgt 100 GiB (`LUMEN_BACKUP_QUOTA_BYTES`). Regelmäßig Host-Speicher und `docker compose ps` prüfen.

## Fehler eingrenzen

Die Compose-Befehle in diesem Abschnitt gelten für den Quellcodeweg. Beim
Containerpaket zuerst den installierten Starter mit `status` bzw. `logs` verwenden.

- API/Worker starten nach einem Boot nicht, weil ein externer Bind-Pfad fehlt: direkte Datenträger-Bindings durch einen dauerhaft lokalen Stamm mit optionalen Unter-Mounts ersetzen; siehe [Speicher-Einrichtung](../docs/storage.md#festplatte-smb-oder-nfs). Docker nicht vom externen Ziel abhängig machen. So bleiben Chat und Einstellungen verfügbar; nur Zugriffe auf das fehlende Speicherziel scheitern.
- Browser meldet `ERR_CERT_AUTHORITY_INVALID` beim lokalen Server: `python3 deploy/trust_local.py` importiert dessen öffentliche CA in den Chromium-NSS-Speicher des aktuellen Benutzers; Seite neu laden, gegebenenfalls Browser neu starten. Keine Zertifikatsprüfung abschalten. Das Skript berücksichtigt den alten und neuen NSS-Pfad gemäß [Chromium-Dokumentation](https://chromium.googlesource.com/chromium/src.git/+/refs/heads/main/docs/linux/cert_management.md). Für Firefox das exportierte öffentliche CA-Zertifikat über dessen Zertifikatsverwaltung importieren.
- UI zeigt Serverfehler: Referenz-ID mit `docker compose logs api` abgleichen. Logs enthalten Fehlertyp und ID, keine Anfragekörper oder Schlüssel.
- Auftragsdienst nicht bereit: `docker compose ps` und `docker compose logs --tail 80 worker`. Aufträge bleiben in PostgreSQL. Nach unklar abgebrochener Ausführung erfolgt kein blindes Wiederholen.
- Modell liefert HTTP 401/403: eigene Zugangsdaten, Anbieterfreigabe und Verfügbarkeit prüfen. Ein Eintrag im Modellkatalog beweist noch keine erfolgreiche Inferenz.
- Backup schlägt fehl: freien Speicher/Quota, Gerätewiderruf und CA-Vertrauen prüfen. `restic check --read-data` und Restore-Probe liefern stärkere Evidenz als ein Upload-Erfolgsbericht.

## Auftragslimits

`LUMEN_USER_PENDING_TASKS` begrenzt offene interaktive Aufträge je ausführendem
Konto auf standardmäßig 20. Unabhängig davon begrenzt
`LUMEN_TASK_SCOPE_PENDING_TASKS` Aufträge im bestehenden internen Daten- und
Rechtebereich (`tasks.workspace_id`) über alle Ausführenden auf standardmäßig 100.
Zählung, Zuordnungen und Zugriffsrechte bleiben unverändert. Bereits konfigurierte
Grenzwerte für diesen gemeinsamen Bereich müssen von `LUMEN_WORKSPACE_PENDING_TASKS`
unter den neuen Schlüsselnamen übernommen werden; ein Alias für den bisherigen
Namen besteht nicht.
`LUMEN_USER_TASKS_PER_HOUR` begrenzt neu angelegte interaktive Aufträge je Konto
weiterhin auf standardmäßig 100 pro Stunde. Automatische Photos-Aufträge zählen
nicht zu diesen interaktiven Budgets.

`LUMEN_PHOTO_PREVIEWS=false` hält die automatische Planung von Vorschauen und
lokaler Personen-/Motivanalyse gemeinsam an. Bereits eingeplante Aufträge dürfen
auslaufen; vor Backup oder Migration sind zusätzlich die bestehenden Idle- und
Drain-Prüfungen nötig. Die Hintergrundspur bleibt auf zwei offene Aufgaben,
eine je ausführendem Konto und einen ausführenden Worker begrenzt. Fehlgeschlagene
Analysen werden höchstens dreimal automatisch versucht, mit einer bzw. zwei
Minuten Abstand; ein manueller neuer Versuch setzt dieses Fehlerbudget zurück.
Manuelle Pausen und Abbrüche werden nicht automatisch aufgehoben. Eine aktivierte
Bibliothek kann `auto_analysis` ausschalten; alte Settings-Clients ohne dieses
Feld erhalten einen bereits gesetzten Opt-out.

## Entwicklungsumgebung und Tests

Python 3.14 und Node 24 verwenden. Tests benötigen PostgreSQL. Eine getrennte lokale Entwicklungsinstanz läuft über `compose.dev.yaml` auf 127.0.0.1:18672. Werte für `LUMEN_DB_PASSWORD`, `LUMEN_SETUP_TOKEN`, `LUMEN_SECRET_KEY` gehören in `.runtime/dev.env` (0600), nicht in Git.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
docker compose --env-file .runtime/dev.env -f compose.dev.yaml up -d
.venv/bin/python scripts/manage.py serve
# weiteres Terminal:
.venv/bin/python scripts/manage.py worker
npm --prefix web ci
npm --prefix web run dev
```

Für `pytest` eine separate Datenbank `lumen_test` im Entwicklungs-PostgreSQL anlegen. `tests/conftest.py` verwendet ausschließlich diese Datenbank. Browser-Tests nutzen ein synthetisches Konto. `scripts/check_stack.py` ist absichtlich nur für eine **frische lokale** Compose-Testinstallation vorgesehen und verweigert eine bereits eingerichtete Instanz. `scripts/check_bridge.py` ergänzt den echten MCP-/Restic-Test; dessen Zugangsdaten liegen ausschließlich in `.runtime/`.

Updates: [geprüfter Update-Weg](../docs/updates.md) mit verschlüsselter Sicherung, neuen Volumes, Migrations-/Healthcheck und dauerhaftem Umschaltpunkt. Vor der Freigabe einer neuen Installation ist ein automatischer Rückfall möglich; nach neuen Schreibzugriffen wird niemals blind auf ältere Daten zurückgeschaltet.
