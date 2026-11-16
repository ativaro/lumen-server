# Unabhängige Diagnose

Autorisierter Entwurf: `lumen-unabhaengige-diagnose.html`, 16.11.2026.
Server-Ausgangspunkt: `06be380d`, installiertes Produkt `cfa33636`.
Desktop-Ausgangspunkt: `e94c7a41`; Mobile: `22969a6a`.

## Vertrag

- Der Diagnoseprozess läuft in Rust außerhalb des normalen API-/Worker-Starts.
  Er benötigt weder Sprachmodell noch funktionierende Lumen-Anmeldung oder
  App-Datenbank. Sein eigener Zugang ist vom normalen App-Zugang getrennt.
- Desktop und Mobile behalten einen lokalen Einstieg. Die Browseransicht wird
  unabhängig von der App ausgeliefert. Ohne lokal vorhandene Ansicht oder
  erreichbaren Auslieferungsweg kann ein neuer Browseraufruf offline nicht laden.
- Prüfschritte liefern Quelle, Zeitpunkt und begrenzte Aussage. `passed`,
  `failed`, `unavailable` und `skipped` sind verschieden. Prozess läuft,
  Betriebsbereitschaft und tatsächlicher Nutzerablauf sind verschiedene Belege.
- Ein unerreichbarer Host liefert keinen erfundenen Container-/Datenbankzustand.
  Fehlende Einrichtung oder Berechtigung sperrt die betreffende Aktion.
- Serverziele stammen ausschließlich aus geschützter Betreiberkonfiguration.
  Anfragen dürfen weder URLs, Kommandos, Container noch Namespaces frei wählen.
- Neustarts brauchen einen kurzlebigen, an Ziel und Umfang gebundenen Plan,
  frische Prüfung laufender Arbeiten und explizite Bestätigung. Bei unbekanntem
  Arbeitszustand oder fehlender sicherer Unterbrechung gibt es keinen Neustart.
- Keine personenbezogenen Inhalte, Schlüssel oder rohen Logs im Bericht. Keine
  Sprachmodellaufrufe durch die technische Prüfung. Keine Datenmigration.

## Abnahme

1. Dienst startet ohne die Umgebungsvariablen des normalen Lumen-Backends.
2. Fehlende KI verhindert weder Grundprüfung noch Bericht.
3. Fehlende API liefert weiter Diagnoseoberfläche und unabhängige Laufzeitdaten.
4. Bei unerreichbarem Host bleiben abhängige Prüfungen unbekannt.
5. Fremde Ursprünge, ungültige Sitzungen und veränderte Pläne werden abgelehnt.
6. Fehlende Rechte, aktive Arbeit und konkurrierende Vorgänge sperren Neustarts.
7. Tatsächliche Ausfälle und Rückkehr werden in isolierter Umgebung geprüft.
8. Panorama, schmale Ansichten, Tastatur, Nativeinstiege und Fehlerwege prüfen.
9. Quelle, Prüfung, Installation und verbleibende Grenzen im vorhandenen
   Abnahmebeleg getrennt festhalten.

## Ausführen des aktuellen Prüfstands

Der native Backend-Build enthält den CLI-Einstieg. Die Oberfläche wird getrennt
gebaut: `npm --prefix web run build:diagnostics`. Nur `web/dist-recovery/` wird als
statischer Webinhalt benötigt; keine App-Daten oder Modelle kopieren.

`lumen-backend diagnostics init PRIVATE_DIR HTTPS_DIAGNOSTICS_ORIGIN LUMEN_ORIGIN`
erzeugt in einem absoluten, privaten Verzeichnis eine neue Konfiguration und
`operator.key` (0600). Bereits vorhandene Konfigurationen werden nicht
überschrieben. Der Schlüssel gehört weder in Chat noch URL oder Browser-Speicher.
Den Webinhalt in das konfigurierte `assets`-Verzeichnis legen. Dann
`lumen-backend diagnostics serve PRIVATE_DIR` als eigenen Dienst starten,
außerhalb des normalen API-/Worker-Containers und seiner Startabhängigkeiten.
Der Standard-Listener liegt nur auf `127.0.0.1:8095`. Ein eigener HTTPS-Ursprung
benötigt den vorhandenen geschützten Reverse-Proxy; den internen HTTP-Port nicht
öffentlich freigeben. Für isolierte lokale Tests ist ein Loopback-HTTP-Ursprung
zulässig.

Optional: `api_origin` ist der interne Ursprung für `/readyz`; ohne ihn prüft der
Dienst den begrenzten öffentlichen `/api/status`. `kubernetes` enthält nur die
festen Felder `origin`, `namespace`, `app_pod`, `database_pod`, `containers`,
`token_file` und `ca_file`. Eine eigene ServiceAccount-Freigabe darf nur die beiden
benannten Pods lesen. `database_url_file` verweist auf eine private separate
Verbindung mit ausschließlich CONNECT-Recht, ohne Zugriff auf Nutzertabellen.
Keinen App-Eigentümer-/Superuserzugang dafür verwenden. Diese Quellen sind
optional; ihr Ausfall darf Anmeldung und Oberfläche nicht verhindern.

Die normale Settings-Ansicht erhält den getrennten Ursprung aus
`LUMEN_DIAGNOSTICS_ORIGIN`; er muss HTTPS verwenden und vom App-Ursprung
abweichen. Desktop und Mobile bieten außerdem eine lokal gerenderte Ansicht und
einen expliziten Link zum eigenen Diagnosezugang ohne Serveranmeldung.

Die Helm-Option `diagnostics.enabled` richtet dafür eine eigene Deployment,
ServiceAccount und HTTPS-Ingress ein. `diagnostics.origin` und
`diagnostics.existingSecret` sind erforderlich. Der Dienst erhält ausschließlich
die eigene Konfiguration, seinen kurzlebigen Kubernetes-Zugang und statische
Webdateien aus dem geprüften Webimage, keine App-Volumes oder App-Zugangsdaten.
Das Webimage hält diese Dateien außerhalb seines öffentlichen `/srv`-Verzeichnisses.
Die Role erlaubt nur GET auf die beiden konfigurierten Pods. Der eigene Dienst
wird beim Anhalten der normalen App weder skaliert noch über deren Ingress geführt.

## Noch offene Umsetzung

Dieser Stand ist eine lesende Diagnose, keine abgeschlossene Reparaturfunktion.
Ein Neustart-Aktuator ist nicht implementiert. Der bestehende Wartungsmarker
hält bereits laufende Worker nicht durchgehend an; darauf darf deshalb noch
keine Neustartfreigabe aufbauen. Der sichere Unterbrechungsnachweis, echte
Container-Ausfalltests und Speicherprüfung sind noch offen. Die Nativeinstiege sind getestet, aber nicht
als Desktop-Update oder TestFlight-Version veröffentlicht. Aktuelle Ergebnisse
stehen ausschließlich im vorhandenen `acceptance.md` des Entwicklungsroots.
