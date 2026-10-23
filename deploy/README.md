# Installation und Betrieb

## Lokaler Start

Für neue Installationen ist der [private Downloadstart](../docs/private-install.md) mit dem [fertigen Containerpaket](container/README.md) vorgesehen: Docker und Compose genügen, der Zielhost baut keine Images. Der folgende Quellcode-Weg bleibt für Entwicklung und bestehende Installationen erhalten.

`./install-source.sh` erzeugt `.env` mit Modus 0600 und startet die Compose-Dienste. Bestehende Schlüssel und Daten werden nicht ersetzt. Standard: HTTPS auf `127.0.0.1:18443`; Datenbank und Restic-Dienst haben keine Host-Portfreigabe. Der API-Eingang ist ausschließlich über Caddy erreichbar.

Für eine VM `--origin https://HOST:PORT --bind IP` angeben. Ohne `--email` erstellt Caddy eine lokale CA. Deren **öffentliches** Root-Zertifikat auf Clients vertrauen bzw. dem Connector per `--ca-file` übergeben. Niemals `root.key` verteilen. Bei einer öffentlichen Domain `--email` für ACME verwenden; Port 443 muss passend erreichbar sein. Ein vorhandener Reverse Proxy benötigt dieselbe kanonische `LUMEN_ORIGIN` und darf keine zweite, ungeschützte API veröffentlichen.

## Einrichtung

1. Webadresse öffnen, Einrichtungsschlüssel aus `.env` verwenden und erstes Konto anlegen.
2. In Einstellungen einen zweiten Faktor einrichten; Recovery-Codes separat verwahren.
3. KI-Anbieter und Modell einstellen. Modell-ID hat die Form `anbieter/modell`. OpenCode wird beim Imagebau gepinnt und mit SHA-256 überprüft.
4. Weitere Benutzer einladen. Persönliche Inhalte bleiben kontogebunden; Materialien werden gezielt über Projekte und ihre Zugriffsrechte geteilt.
5. Geräte koppeln und eine Sicherung/Restore-Probe mit Testdaten durchführen.

Für Ollama Cloud: Anbieter-ID `ollama-cloud`, passende Modell-ID `ollama-cloud/MODELL`, Basis-URL `https://ollama.com/v1` und eigener API-Schlüssel. Weitere kompatible API-Ursprünge muss die Administration ausdrücklich mit `LUMEN_PROVIDER_ORIGINS` freigeben (kommagetrennte reine HTTPS-Ursprünge). Keine lokalen Metadaten-/Adminadressen freigeben.

## Grafischer Betrieb

Der lokale Host-Assistent ist über **Lumen Server · Betrieb** nutzbar.
Einrichtung, VPS-Zugriff und signierte private Releases: [Host-Assistent](../docs/host-console.md).

## Daten und Wiederherstellung

Compose-Volumes:

- `db-data`: Benutzer, verschlüsselte Providerkonfiguration, Notizen, Aufträge, Queue und Routinen.
- `app-data`: Uploads und getrennte Engine-Profile.
- `backups`: bereits am Client verschlüsselte Restic-Repositories.
- `caddy-data` / `caddy-config`: TLS-Daten einschließlich gegebenenfalls privater lokaler CA.
- `.env`: Server-Schlüssel. Ohne ursprüngliches `LUMEN_SECRET_KEY` bleiben gespeicherte Providerkonfigurationen unlesbar.

Alle diese Bestandteile gehören in die **separat verschlüsselte Administratorsicherung**. Für einen konsistenten Export API/Worker im Wartungsfenster stoppen, PostgreSQL mit `pg_dump -U lumen -Fc lumen` exportieren, Volumes und `.env` sichern, Dienste wieder starten. Nicht die aktive PostgreSQL-Datendirectory kopieren. Wiederherstellung zuerst auf einer getrennten Testinstanz prüfen; `.env` und privaten CA-Schlüssel nie in Tickets/Git hochladen.

Normale Gerätezugänge dürfen append-only Backups anlegen und lesen, aber keine vorhandenen Blöcke/Snapshots entfernen. Retention erfordert einen gesonderten administrativen Wartungsweg mit Prüfung; nicht einfach append-only abschalten. Das Standardlimit pro Geräte-Repository beträgt 100 GiB (`LUMEN_BACKUP_QUOTA_BYTES`). Regelmäßig Host-Speicher und `docker compose ps` prüfen.

## Fehler eingrenzen

- API/Worker starten nach einem Boot nicht, weil ein externer Bind-Pfad fehlt: direkte Datenträger-Bindings durch einen dauerhaft lokalen Stamm mit optionalen Unter-Mounts ersetzen; siehe [Speicher-Einrichtung](../docs/storage.md#festplatte-smb-oder-nfs). Docker nicht vom externen Ziel abhängig machen. So bleiben Chat und Einstellungen verfügbar; nur Zugriffe auf das fehlende Speicherziel scheitern.
- Browser meldet `ERR_CERT_AUTHORITY_INVALID` beim lokalen Server: `python3 deploy/trust_local.py` importiert dessen öffentliche CA in den Chromium-NSS-Speicher des aktuellen Benutzers; Seite neu laden, gegebenenfalls Browser neu starten. Keine Zertifikatsprüfung abschalten. Das Skript berücksichtigt den alten und neuen NSS-Pfad gemäß [Chromium-Dokumentation](https://chromium.googlesource.com/chromium/src.git/+/refs/heads/main/docs/linux/cert_management.md). Für Firefox das exportierte öffentliche CA-Zertifikat über dessen Zertifikatsverwaltung importieren.
- UI zeigt Serverfehler: Referenz-ID mit `docker compose logs api` abgleichen. Logs enthalten Fehlertyp und ID, keine Anfragekörper oder Schlüssel.
- Auftragsdienst nicht bereit: `docker compose ps` und `docker compose logs --tail 80 worker`. Aufträge bleiben in PostgreSQL. Nach unklar abgebrochener Ausführung erfolgt kein blindes Wiederholen.
- Modell liefert HTTP 401/403: eigene Zugangsdaten, Anbieterfreigabe und Verfügbarkeit prüfen. Ein Eintrag im Modellkatalog beweist noch keine erfolgreiche Inferenz.
- Backup schlägt fehl: freien Speicher/Quota, Gerätewiderruf und CA-Vertrauen prüfen. `restic check --read-data` und Restore-Probe liefern stärkere Evidenz als ein Upload-Erfolgsbericht.

## Entwicklung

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
