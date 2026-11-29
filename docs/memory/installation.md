# Lokale Bedeutungssuche

Desktop: Lumen Wissen → Über dich → Bedeutungssuche einrichten, danach im vorhandenen
Einrichtungsassistenten „Bedeutungssuche einrichten · ca. 128 MB Modell“ wählen.
Server: das Serverabbild enthält Modell und getrennte Laufzeit unter `/opt/lumen-memory`
und schaltet die Bedeutungssuche damit für alle Konten ein. Der Server lädt nichts
nach und hat keine eigene Einrichtung; der Status erscheint beim Gedächtnis.
`LUMEN_MEMORY_HOME` zeigt auf ein anderes Paket (Tests, eigene Builds). Fehlt das
Modell, bleibt die Textsuche. Eine früher von Administratoren eingerichtete Umgebung
unter `<Datenverzeichnis>/memory-search/model` wird nicht mehr gelesen.
Gedächtnis-/Lernfreigaben und Synchronisation werden dadurch nicht aktiviert.
Der Wizard zeigt auch Lösungen/automatische Übernahme und den Ressourcenhinweis.

Qualifizierte erste Plattform: Linux x86_64 mit AVX2, wie das
gepinnt ausgelieferte Serverimage (Server ohne Python-Suchumgebung, Stand 13.11.2026). Andere Plattformen behalten die Textsuche.
Server: dauerhaft rund 500 MiB Arbeitsspeicher für ein gemeinsames Modell.
Desktop: zusätzlich während einer lokalen Suche; 128 MB Modelldateien,
Laufzeitpakete und bis zu 256 MiB Index. Die Einrichtung verlangt 1 GiB freien
Speicher. Der frische Testdownload belegte einschließlich Python-Paketen 317 MiB.

Server-Installer `rust/src/memory_install.rs` (Imagebau
`lumen-backend memory-install DIR`): feste Modellrevision, die ONNX-Runtime-Bibliothek
aus dem gepinnten onnxruntime-1.30.0-Wheel, alles mit SHA-256 geprüft und erst nach
bestandener Prüfung atomar veröffentlicht; keine virtuelle Umgebung, keine Python-Pakete.
Keine Suche lädt automatisch aus dem Netz nach. Modellkarte, Lizenz und die Originalhinweise
der Bibliothek werden mit installiert. Der Desktop verwendet seinen eigenen Installer.
Ein fehlgeschlagener Download bricht den Imagebau ab und veröffentlicht keine
unvollständige Umgebung.

Desktop nutzt den bestehenden abbrechbaren Setup-Prozess; der Server bringt das Modell
im Abbild mit. Auf dem Server lädt der native Worker das Modell beim Start
einmal in seinem eigenen Prozess und Speicherbudget. Beim ersten Start wird nichts
vorab berechnet: Jede Suche eines Kontos erfasst bis zu 32 Fragmente
(`LUMEN_MEMORY_BATCH`), ein Hintergrundschritt setzt bis 20 s nach der letzten Suche
fort. Bis ein Eintrag erfasst ist, zählt für ihn die Wortsuche. Der Index liegt
zusätzlich unter `memory-index/accounts/<Konto>`; gespeicherte Einträge bleiben unverändert.
API und Werkzeugprozesse verwenden dessen privaten Unix-Socket; Konto- und Notiz-/Gedächtnisindizes bleiben getrennt.
Am Desktop gilt weiterhin der separate lokale Suchprozess. Bei fehlendem,
überlastetem oder ausgefallenem Dienst bleibt die Textsuche verfügbar.
Ein verfügbares Modell aktiviert weder Lernen noch neue Inhaltsfreigaben.

## Historische Installationsabnahme vom 08.10.2026

Prüfungen: frische native Installation mit echten Downloads, Prüfsummen und
mehrsprachigem Abruf; Server-Setup mit echten HTTP-/PostgreSQL-Rechten; Fehler/Abbruch
vor Aktivierung; Wizard-Einstellungen; Web-Komponente mit Tastatur und 320–1440 px.
Der Browser-Komponententest simuliert die Setup-Antwort, die echte Installation
wurde separat durch den authentifizierten HTTP-Endpunkt durchgeführt.
Seit der kontrollierten Installation am 08.10.2026 ist der persönliche Zwischenstand
auch in der lokalen Benutzerinstallation aktiv: Desktop-Dateien aus `9d2b246`,
Server API/Worker `lumen-server-memory:d894dd5`, Web
`lumen-server-web-memory:d894dd5`. Beide Suchumgebungen sind installiert und mit
synthetischer deutsch/englischer Suche geprüft. Bestehende Freigaben unverändert;
persönlicher Sync und Server-Lernen bleiben opt-in. Offene Desktopfenster behalten
ihren geladenen Stand bis zum nächsten Öffnen. Projektabgleich und vollständige
Abrufparität sind noch nicht freigegeben. Keine Forgejo-Aktualisierung in diesem Schritt.

## Ressourcenabnahme 08.10.2026

Separater Compose-Teststack mit echten API-, Worker-, PostgreSQL-, Caddy- und
Restic-Diensten, zusammen 1 CPU Quota und 1.872 MiB harte Containerlimits,
Swap abgeschaltet. API/Worker je 736 MiB und 0,35 CPU; DB 224 MiB/0,20 CPU;
Web 128 MiB/0,05 CPU; Restic 48 MiB/0,05 CPU. Keine Produktionsdaten verwendet.
Dies begrenzt die App-Dienste; es ist keine vollständige VM mit mitgemessenem Gastkernel.

Frisches Modell über authentifizierten Setup-Endpunkt installiert (22,65 s).
Danach tatsächlicher deutsch/englischer Abruf in API und Worker (~2,1 s).
5.000 synthetische kurze Einträge wurden mit begrenzten Hintergrundläufen in
78,44 s vollständig aufgebaut; zeitweise Textfallback blieb sichtbar. Suchprozesse
maximal ca. 506,2 MiB RSS, gesamter Workercontainer maximal 548,13 MiB; kein OOM,
kein Limitereignis und kein Neustart. Weitere Container-Spitzen: API 108,38 MiB,
DB 146,67 MiB, Web 31,41 MiB, Restic 15,87 MiB (nicht notwendigerweise gleichzeitig).

Der erste Lauf entdeckte eine zu früh freigegebene Modellsperre beim Prozessabbau.
Ein deterministischer Prozesstest reproduziert diese Überlappung; die Sperre bleibt
jetzt bis zum Prozessende bestehen. Die obigen Werte stammen aus der korrigierten
Version. Das damalige Python-Prüfskript ist mit dem Python-Encoder entfallen; die Werte
dieses Abschnitts gelten für den Python-Stand vom 08.10.2026.

Nicht behauptet: gleichzeitige Bildverarbeitung, lokale generative Inferenz oder
beliebig viele aktive Nutzer auf 2 GiB. Der generative Lern-/Werkzeugtest wurde
separat gegen den konfigurierten Cloud-Anbieter durchgeführt. Die optionale Suche
benötigt keine GPU und kein lokales generatives Modell.
