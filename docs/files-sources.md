# Dateien, Versionen und Serverquellen

Uploads liegen als unveränderliche UUID-Objekte auf dem Server. Gleicher Name ist
ein Konflikt; eine bestätigte neue Fassung benötigt die aktuelle Datei-ID.
Parallele Änderungen überschreiben sich nicht. Frühere Fassungen bleiben
herunterladbar und zählen weiter zum logischen Speicherlimit der internen
Speicher-/Rechtezuordnung (`LUMEN_WORKSPACE_QUOTA_BYTES`). Das ist keine globale
Arbeitsraumauswahl. Fehlgeschlagene Uploads entfernen ihren temporären Inhalt.
Datei- und Ordnerfreigaben beschreibt [Lumen Drive](files.md).

## Server-/NAS-Quellen bereitstellen

Für optionale NAS-Quellen zuerst einen dauerhaften lokalen Stamm einrichten,
z. B. `/srv/lumen/source-roots`, und das NAS gezielt als Unter-Mount `photos`
bereitstellen. Nicht den optionalen NAS-Mount selbst zum erforderlichen
Container-Bind machen. Der [Speichervertrag](storage.md#festplatte-smb-oder-nfs)
erklärt Mount-Propagation und Verfügbarkeitsgrenzen. Nur gewünschte Unterpfade
werden im Quellenkatalog freigegeben. Für Browserzugriff genügt `api`; für
Fotoimporte benötigt auch `worker` dieselbe Freigabe. Beispiel-Override:

```yaml
services:
  api:
    volumes:
      - type: bind
        source: /srv/lumen/source-roots
        target: /sources
        read_only: true
        bind:
          create_host_path: false
          propagation: rslave
    environment:
      LUMEN_SOURCE_ROOTS: '{"photos":{"path":"/sources/photos","title":"NAS · Fotos"}}'
  worker:
    volumes:
      - type: bind
        source: /srv/lumen/source-roots
        target: /sources
        read_only: true
        bind:
          create_host_path: false
          propagation: rslave
    environment:
      LUMEN_SOURCE_ROOTS: '{"photos":{"path":"/sources/photos","title":"NAS · Fotos"}}'
```

Der lokale Stamm muss vor dem Containerstart existieren und für die benötigte
Mount-Propagation eingerichtet sein. `create_host_path: false` verhindert eine
stille Hostordner-Neuanlage; fehlt der Stamm, verhindert das den Containerstart.
Ein direktes Bind des optionalen NAS wäre deshalb keine Verfügbarkeitslösung.
Die Änderung wird beim erneuten Erstellen der betreffenden Container wirksam.
Beim fertigen Containerpaket liegt der Override im privaten Installationsordner;
anschließend den ausgegebenen Lumen-Starter mit `start` verwenden. Quellinstallationen
verwenden ihren bestehenden Compose-Aufruf. Vorhandene Mounts nicht ungeprüft ersetzen.

Die Serveradministration wählt in **Lumen Drive → Herkunft → Quelle verbinden**
einen der bereitgestellten Namen. `POST /api/sources` akzeptiert nur `root_key`
und ordnet die Quelle dem persönlichen Konto des Administrators zu. Weder ein
freier Serverpfad noch eine Arbeitsraum-ID wird im Browser eingegeben. Andere
Konten erhalten dadurch keinen Zugriff. `GET /api/source-options` ist ebenfalls
administrativ; Listen und Inhalte prüfen die vorhandenen Ressourcenrechte.

Die Oberfläche zeigt Herkunft, relative Ordner und Größen. Vorschau/Download
folgen keinen Symlinks; absolute Pfade und `..` werden zurückgewiesen. Pro Ordner
werden höchstens 1.000 Einträge geliefert; größere Listen sind als gekürzt markiert.
Der direkte Web-Quellendownload ist auf 64 MiB begrenzt. Große reguläre Drive-Dateien
und Fotoimporte haben eigene [Quelllese- und Arbeitsbudgets](large-sources.md).
Die Quelle bleibt lesend. Fehlende/nicht lesbare konfigurierte Pfade melden einen
Fehler. **Grenze:** der reine Quellenleser prüft keinen Mountmarker; ein nach
NAS-Unmount noch vorhandener leerer Ordner kann daher wie eine leere Quelle
aussehen. Er legt selbst keinen Ersatzordner an. Die Markerprüfung verwalteter
[Speicherziele](storage.md) ist ein anderer Vertrag. SMB/NFS/WebDAV werden durch diesen Quellenendpunkt
nicht auf dem Host gemountet. Zugangsdaten gehören in die private Mount-/Vault-
Konfiguration, nicht in die veröffentlichte Quellenbeschreibung.

Quellvertrag: `server/sources.py`; Prüfungen: `tests/test_sources.py`.
