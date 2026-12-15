# Abhängigkeiten, Prüfsummen und Inventar

Die Server-Images enthalten kein Python: Ihre letzte Stufe beginnt mit
`debian:bookworm-slim`, und es gibt keine Python-Laufzeitsperre mehr
(`requirements.lock` und `requirements-hashed.txt` sind entfallen). Die Fotomodelle (Analyse und Bearbeitung) laufen im Rust-Programm
`lumen-photo-ai` mit eigenem `rust/photo-ai/Cargo.lock`; ebenso das Programm für
SSH-Buildrechner `lumen-code-agent` (`rust/code-agent/Cargo.lock`) und das Programm eines
Außenpostens `lumen-outpost` (`rust/outpost/Cargo.lock`). Die Hinweistexte
ihrer Crates prüft und erneuert `scripts/program_notices.py`. Nur der Image-Bau
verwendet noch eine gehashte Python-Umgebung
(`deploy/photo-export-requirements-hashed.txt`, Versionen in
`deploy/photo-export-requirements.lock`), um die Modelle in einer Baustufe nach
ONNX zu überführen; sie gelangt nicht ins Image.
Docker installiert in den Baustufen ausschließlich Wheels mit `--require-hashes`; ein
unbemerkter Austausch eines Pakets lässt den Build scheitern. Nach einer bewussten
Versionsänderung:

```sh
.venv/bin/python scripts/notices.py
.venv/bin/python scripts/sbom.py
```

Node verwendet das versions-/integritätsgebundene
`package-lock.json` mit `npm ci`. Basisimages sind per Digest fixiert. Beide
Serverabbilder verwenden dasselbe unveränderte OpenCode-Archiv. Der
[Paketschritt](../deploy/engine/README.md) prüft die Hashes des Archivs und der
ausführbaren Datei sowie die genaue Version und erstellt einen Beleg.

`sbom/source.cdx.json` ist ein gegen das CycloneDX-1.5-Schema validiertes
**Quell-/Build-Inventar** mit Web-/Python-Paketen, Engine und Basisimages. Es enthält
keine Konten, Providerkonfiguration oder persönlichen Daten. Optionale native
Canvas-Pakete sind PDF.js-Buildabhängigkeiten und kein Bestandteil des Browser-
JavaScript. Vollständige Betriebssystem-/Binärinventare gehören bei der späteren
Veröffentlichung fertiger Container zusätzlich zu jedem konkreten Image-Digest.
Dieses Quellinventar ersetzt sie nicht.

## Rust-Updater und mitgelieferte Werkzeuge

`updater/Cargo.lock` bindet die Rust-Abhängigkeiten. Der Updater läuft statisch
gebaut in einem Scratch-Image. Docker CLI, Compose und restic werden aus per
SHA-256 gebundenen Quellen mit den geprüften Modulständen in
`deploy/updater-tools/` neu gebaut; Build-Informationen, Quellenarchive und
Lizenztexte sind im Image enthalten. Die geänderten Werkzeugversionen tragen
den Zusatz `lumen.1` (Docker) bzw. `lumen.2` (Compose und restic). Details und bekannte Scanbefunde stehen in
[deploy/updater-tools/README.md](../deploy/updater-tools/README.md).

`scripts/notices.py` ergänzt die Rust-Lizenztexte unter `licenses/updater/`.
`scripts/collect_go_notices.py --build-info` liest die tatsächlichen Go-Build-
Informationen; deren Notices liegen unter `licenses/updater-tools/`.
`scripts/sbom.py` nimmt diese Komponenten in das Quellinventar auf. Für jedes
fertige Updater-Image bleiben zusätzlich ein Image-Scan und `cargo audit` nötig.
Ein sauberer Rust-Audit ersetzt den Scan der mitgelieferten Go-Werkzeuge nicht.

Historische Prüfung vom 06.10.2026: alle damals 54 Python-Pakete mit festgelegten Hashes tatsächlich
heruntergeladen; Docker-API-Image mit erzwungenen Hashes gebaut. `pip-audit` und
`npm audit --omit=dev` melden zum Prüfzeitpunkt keine bekannten Schwachstellen.
Audits müssen für jeden Release wiederholt werden. Lizenztexte bleiben separat
unter `licenses/`; Lumens eigene Lizenz ersetzt keine Bedingungen von Abhängigkeiten.

Quellen: [PyPI-Release-Metadaten](https://docs.pypi.org/api/json/),
[pip: sichere Installation](https://pip.pypa.io/en/stable/topics/secure-installs/),
[npm SBOM](https://docs.npmjs.com/cli/v11/commands/npm-sbom/).

## Konkrete Container-Images und historische Inventare

`scripts/sbom_images.py --syft /pfad/zu/syft` scannt die tatsächlich laufenden
Compose-Images anhand ihrer unveränderlichen Image-ID. Es liest weder Volumes
noch Laufzeitkonfigurationen. API/Worker teilen ein Inventar; Web, PostgreSQL und
Rest-Server erhalten eigene CycloneDX-/Syft-Dateien. `manifest.json` bindet alle
Dateien per SHA-256 an die Image-IDs. Ergebnisse unter `.runtime/image-sbom/` sind
Release-Artefakte und müssen mit dem jeweiligen privaten Release ausgeliefert
werden, sobald dessen Ziel festgelegt ist.

Geprüft mit [Syft 1.54.0](https://github.com/anchore/syft/releases/tag/v1.54.0),
Linux-amd64-Archiv SHA-256
`54a87372498168b2d033e876fd41fa4e8035b872699e525a57046e1f2f09c860`.
Das Prüfwerkzeug gehört nicht zur Lumen-Laufzeitinstallation. Die damalige Analyse
fand 159 API-, 179 Web-, 151 DB- und 41 Rest-Pakete; CycloneDX führt zusätzlich
Dateikomponenten. Zählungen gelten nur für die geprüften Images.

**Offene Grenze:** im OpenCode/Bun-Binary eingebettete JavaScript-Abhängigkeiten
sind nicht vollständig durch Syft identifiziert. Das Quellinventar nennt die
gepinnte Engine, ersetzt aber keine vollständige upstream Bundle-Stückliste.
Einige Go-Pakete liefern keine Lizenzmetadaten. Diese Lücken bleiben vor einem
Container-Release zu klären; ein erzeugtes Inventar ist keine Lizenzfreigabe.

## Quellinventar für den Umstieg auf OpenCode 2

Die [festgelegten Quelldateien](../deploy/engine/upstream.json) gehören zum
[Quellstand von OpenCode 2.4.6](https://github.com/anomalyco/opencode/tree/9f37636147b5426080bb14cac524cca7ca71f116).
Sie beschreiben den Kandidaten für den gemeinsamen Client. Welche Engine im
Serverabbild liegt, ergibt sich aus dessen Baubeleg.

Für eine vorhandene Kopie der Paketdaten und einen geprüften Syft-Scanner:

```sh
python3 scripts/sbom_upstream.py --source "$METADATEN" --syft "$SYFT"
```

Die Pfade unter `$METADATEN` entsprechen dem Quellbaum. Mit `--source` gibt
es keinen Download fehlender Dateien. Ohne diese Option ruft das Skript die
festgelegten Dateien von GitHub ab. Es prüft die Version gegen den Rust-Client
und die SHA-256-Werte vor dem Scan und führt keine gelesenen Bauskripte aus.
Syft erhält nur die geprüften Dateien in einem leeren Verzeichnis. Bei Erfolg
liegen beide Inventare unter `.runtime/image-sbom/` und der Herkunftsnachweis
unter `.runtime/opencode-source-inventory/provenance.json`. Ein fehlgeschlagener
Lauf bestätigt keine früheren Ergebnisse. Die Drittanbieterhinweise und das
tatsächlich ausgelieferte Programm sind getrennt zu prüfen.

## Erweiterte Nachweise · 06.10.2026

Die vier damaligen Compose-Images wurden erneut nach Image-ID inventarisiert.
Zusätzlich wurden `bun.lock`, Paketmanifeste und Buildskript von OpenCode v1.18.34
(Commit `aec0b9a6d8898f68f923aaf08b7306d931fd9d76`) gelesen und per SHA-256
dokumentiert. Syft erfasste daraus 2.214 npm-Pakete. Das ist ein konservatives
**Upstream-Quellinventar** einschließlich Build-/Workspace-Abhängigkeiten, weiterhin
keine bytegenaue Stückliste des fertigen Bun-Bundles. Es liegt unter
`.runtime/image-sbom/opencode-upstream.*`; Herkunft unter
`.runtime/opencode-source-inventory/provenance.json`.

`scripts/collect_go_notices.py` sammelt versionsgebundene Lizenz-/Notice-Texte aus
dem Go-Modulproxy ohne Quellcode auszuführen. Aktueller Lauf: 166 Komponenten,
164 mit Textnachweisen; Rest-Server `v0.14.0+dirty` hat nur einen gekennzeichneten
Upstream-Referenztext. Der generierte Caddy-Hauptmoduldatensatz ist weiterhin nicht
aufgelöst. Belege und Hashes liegen unter `.runtime/go-notices/manifest.json`.
Die Texte müssen zusammen mit konkreten privaten Image-Releases verpackt werden;
eine bloße Lizenzkennung aus dem Scanner reicht dafür nicht.

Offen vor einer Container-Veröffentlichung bleiben die genaue Bündelzuordnung
und Notices für OpenCode/Bun sowie die beiden genannten Herkunftsgrenzen. Diese
Punkte werden nicht als erledigt oder pauschal lizenzkonform markiert.

Quellen: [OpenCode-Buildskript](https://github.com/anomalyco/opencode/blob/aec0b9a6d8898f68f923aaf08b7306d931fd9d76/packages/opencode/script/build.ts),
[Go-Lizenz](https://github.com/golang/go/blob/go1.26.0/LICENSE),
[Gosu 1.19](https://github.com/tianon/gosu/blob/1.19/LICENSE),
[Rest-Server 0.14.0](https://github.com/restic/rest-server/blob/v0.14.0/LICENSE)
(eigener Build aus `deploy/rest-server/Dockerfile`, Upstream-Commit ad130de0). Die Moduldatei
verwendet Go 1.26, golang.org/x/crypto v0.61.0 und golang.org/x/sys v0.51.0. Der
Go-Quelltext bleibt unverändert. Das Hauptmodul meldet `(devel)`.
