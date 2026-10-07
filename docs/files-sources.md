# Dateien, Versionen und Quellen

Uploads liegen als private UUID-Objekte auf dem Server. Gleicher Name ist ein
Konflikt; eine bestätigte neue Version benötigt die noch aktuelle Datei-ID.
Parallele Änderungen überschreiben sich nicht. Alte Fassungen bleiben
herunterladbar, „Als neue Fassung“ erstellt eine weitere Version. Alle Fassungen
zählen zur Workspace-Quota. Fehlgeschlagene Uploads entfernen ihre temporäre Datei.

Zusätzliche Server-/NAS-Ordner werden zunächst auf dem Docker-Host eingebunden.
Ein Administrator reicht ausschließlich gewünschte Ordner schreibgeschützt an
`api` weiter, beispielsweise in `compose.override.yaml`:

```yaml
services:
  api:
    volumes:
      - /mnt/nas/photos:/sources/photos:ro
```

In `.env` die erlaubte Auswahl hinterlegen:

```dotenv
LUMEN_SOURCE_ROOTS={"photos":{"path":"/sources/photos","title":"NAS · Fotos"}}
```

Nach `docker compose up -d` in Files → Herkunft → Quelle verbinden die Quelle
explizit einem verwalteten Arbeitsraum zuordnen. Andere Arbeitsräume sehen sie
nicht. Der Browser kann keine beliebigen Serverpfade freigeben. Zugangsdaten
gehören in die lokale Mount-/Vault-Konfiguration, nicht in diese JSON-Auswahl.

Die Oberfläche zeigt Herkunft, relative Ordner und Größen. Vorschau/Download
folgen keinen Symlinks; absolute Pfade und `..` werden zurückgewiesen. Maximal
1.000 Einträge pro Ordner und 64 MB pro Web-Download. Die Quelle bleibt lesend,
Uploads beziehen sich auf „Auf diesem Server“. Nicht erreichbare Quellen werden
als Fehler angezeigt. SMB/WebDAV werden hier nicht selbst eingehängt: Ein
plattformunabhängiger Mount-/Credential-Wizard ist eine weitere Ausbaustufe.
