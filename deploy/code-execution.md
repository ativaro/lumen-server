# Lumen Code: Entwicklung und externe Ausführung

OpenCode läuft als eigener, durch Landlock und seccomp eingeschränkter Prozess im
festen Lumen-Code-Dienst. Projektdateien, Gesprächsprofile und gespeicherte Fassungen
bleiben im bestehenden Code-Datenspeicher. Ein Code-Projekt startet keine Docker-
Container oder Kubernetes-Pods; der Dienst benötigt weder Docker-Socket noch
Kubernetes-Verwaltungsrechte. Linux mit Landlock ABI6+ und libseccomp ist erforderlich.
Fehlt die Isolation, schlägt der Start geschlossen fehl.

Jedes Gespräch erhält sein eigenes Profil. Nur die aktuelle Arbeitskopie und das
eigene Profil sind erreichbar; andere Profile, Laufzeitschlüssel, Serverdaten und
Prozessumgebungen bleiben gesperrt. Projektdateien sind im Planmodus schreibgeschützt.
Metadatenänderungen sind gesperrt, da Prozesse keine eigene Mount-Namensraumgrenze
mehr haben. Der native Prozess erhält ausschließlich die ausgewählte Modell-/MCP-
Verbindung und, wenn eingerichtet, den privaten SSH-Befehlsbroker. Es werden keine
Serverumgebung oder offenen Controller-Dateideskriptoren übernommen.

Ohne Ausführungsziel sind Dateiwerkzeuge, Code-Chat, Git-Prüfung und Projektexport
nutzbar. Shellbefehle, Tests und Builds werden nicht ausgeführt. Die Oberfläche und
der Modellkontext zeigen diese Grenze ausdrücklich. Es gibt kein automatisch
gewähltes lokales Ziel und keinen Ersatzlauf. Alte lokale Zielmarkierungen bedeuten
nur „nicht eingerichtet“; vorhandene Projektdateien und Gesprächsprofile bleiben
unverändert. Keine Datenmigration.

Statische HTML-/JavaScript-Apps werden über den vorhandenen isolierten Desktop-
Vorschaubereich direkt als Dateien gelesen, ohne Startbefehl oder Buildziel. Eine
CSP-Sandbox sperrt Serverzugriffe, Formulare und fremde Netzverbindungen. Apps mit
eigenem Server verwenden das gewählte SSH-Ziel und einen privaten SSH-Tunnel.
Die Browser-Vorschau wird auf einer getrennten HTTPS-Adresse geöffnet (Einrichtung unten).

Prozessausgaben externer Jobs liegen unter jobs/build bzw. jobs/plan, getrennt von
Projektdateien und Gesprächsprofilen. LUMEN_CODE_LOG_BYTES (Standard16MiB) und
LUMEN_CODE_LOG_RETENTION_DAYS (StandardsiebenTage) begrenzen aufbewahrte Ausgaben.
Archivieren/Widerruf beendet die zugehörigen Prozesse. Ein Dienstneustart startet
keine alten Befehle neu. Der Betreiber dimensioniert den festen Code-Dienst passend
für seine gleichzeitig geöffneten Engines; keine dynamischen Projektcontainer.

## Lumens eigener Rechner

Der Code-Dienst stellt neben den Projekten auf `127.0.0.1:8034` (Laufzeitschlüssel) jedem
Auftrag eine Shell bereit (`rust/src/own_computer.rs`). Ordner:
`LUMEN_CODE_ROOT/.computer/<Person>/<Gespräch>/` mit `box/` (Arbeitsordner, HOME, TMPDIR;
dort bleiben Dateien und mit pip oder npm Installiertes) und `jobs/` (Ausgaben und
Rückgabecodes, für Befehle unerreichbar). Befehle laufen in `bash` (mit der eigenen `~/.profile`) in derselben
Landlock-/seccomp-Sandbox wie die Code-Engine: schreibbar nur `box/` (lesbar zusätzlich `/etc/passwd`, `group`, `debian_version`, `services`, `protocols`, `mime.types`, `/dev/zero`), Netz nur HTTPS, DNS
und der eigene Port des Gesprächs. Abweichend darf der Rechner Dateirechte, Eigentümer,
Zeitstempel und erweiterte Attribute ändern (git, pip, tar); diese Aufrufe vermittelt
Landlock nicht, sie treffen jede Datei, deren Pfad ein Befehl kennt, ohne sie lesen oder
beschreiben zu können. Läufe ohne Zuschauer, die Privates und Fremdes gelesen haben,
starten Befehle ohne Netz. Ein Befehl läuft, bis er endet, die Person den Auftrag abbricht,
`lumen_computer_stop` ihn beendet oder der Dienst neu startet; ein Neustart startet nichts
erneut. Der Ordner liegt auf dem Datenträger der Lumen-Daten und bleibt nach dem Löschen
eines Gesprächs bestehen. Die Speichergrenze des Dienstes ist in den Compose-Dateien 2 GB.

## Code-Dienst aus Quellen bauen

Im Repository-Stamm auf einem Linux-x64-Rechner:

```sh
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
```

Der Build verwendet öffentliche, per Digest gepinnte Node-/Python-Images und
denselben geprüften OpenCode-Build wie das API-Image. Die Plugin-Abhängigkeiten
werden aus der vorhandenen Sperrdatei installiert. Eine interne Lumen-Registry,
ein vorgebautes API-Image und Registry-Zugangsdaten sind dafür nicht erforderlich.
Die Linux-Isolation wird erst beim Start der Engine benötigt; ein erfolgreicher
Image-Build allein bestätigt sie noch nicht.

## Externe Builds und Tests über SSH

Ein Code-Projekt kann unter **Build & Test** ein freigegebenes SSH-Ziel auswählen.
Normale OpenCode-Shellbefehle und die Prozessansicht verwenden dasselbe Ziel.
Die Einrichtungsansicht prüft ein bereits freigegebenes Ziel über echtes SSH: System,
Shell, Eigentümer/Rechte des Buildordners, freien Speicher und vorhandene Werkzeuge.
Die Prüfung schreibt keine Projektdateien und ändert das gewählte Ziel erst nach
„Dieses Ziel für das Projekt verwenden“. Ein erfolgreicher Test ist eine Momentaufnahme;
der aktuelle Zugriff und der Hostschlüssel werden bei jeder weiteren Verbindung erneut geprüft.
Die eingeschränkte OpenCode-Engine bleibt auf Lumen Server. Planung liest die lokale Projektkopie;
Remote-Shellbefehle sind im Planmodus gesperrt. Ein nicht erreichbares oder
widerrufenes Ziel erzeugt einen Fehler, keinen lokalen Ersatzlauf.

Der Betreiber richtet einen eigenen unprivilegierten SSH-Buildbenutzer pro
Lumen-Nutzer ein. Dieser Benutzer darf ausschließlich die dafür vorgesehene
Buildumgebung erreichen: Projektbefehle haben dessen volle Rechte. Keine privaten
Dateien, Serververwaltungsschlüssel oder produktiven Zugänge dort hinterlegen.
Der eigene Build-Datenträger braucht eine passende Speicher-/Prozessbegrenzung.
Auf dem Ziel werden Linux auf x86_64 oder ARM64 (aarch64), OpenSSH, `/bin/sh` mit
den üblichen Werkzeugen (`uname`, `ls`, `sha256sum`) und für Git-Aktionen `git`
benötigt; kein Python, keine Docker-Laufzeit, kein Lumen-Dienst und keine Installation
mit Administratorrechten. Lumen überträgt sein statisches Hilfsprogramm
`lumen-code-agent` beim ersten Befehl in `<Buildordner>/.lumen-code-agent/`, benannt
nach seiner SHA-256, und startet es nur, wenn diese Prüfsumme vor jedem Start stimmt.
Fremde Systeme oder Architekturen werden mit einer Meldung abgelehnt. Beim Hochladen
einer neuen Fassung entfernt Lumen dort Kopien, die älter als eine Woche sind.

Im **Code-Dienst**, ausschließlich dort, `LUMEN_CODE_SSH_TARGETS` auf eine private
JSON-Datei setzen. Schlüssel und SSH-Konfiguration schreibgeschützt außerhalb von
`/code-projects` einbinden, z. B. als Kubernetes Secret mit Dateirechten 0400 und
passendem `runAsUser`/`fsGroup`. Niemals in ein Projekt, Image oder Repository
kopieren. Für die SSH-Verbindung wird kein Passwort im Modell oder Browser
gespeichert. Bestehende Betreiber-Konfigurationen bleiben lesbar. Neue Ziele lassen sich auch
unter Einstellungen → Server → Code-Buildrechner einrichten (siehe unten).

Beispiel **ohne echte Zugangsdaten**:

```json
{
  "linux-builder": {
    "title": "Mein Linux-Buildrechner",
    "owners": ["00000000-0000-0000-0000-000000000001"],
    "host": "lumen-builder",
    "config": "/code-ssh/config",
    "root": "/srv/lumen-builds"
  }
}
```

`owners` enthält genau einen Lumen-Nutzer. Mehrere Nutzer bekommen getrennte
SSH-Konten/Zieldefinitionen. `host` ist ein Alias in der vom Betreiber verwalteten
OpenSSH-Konfiguration, kein frei vom Modell gewählter Host. Konfiguration z. B.:

```sshconfig
Host lumen-builder
    HostName build.example.invalid
    User lumen-build
    IdentityFile /code-ssh/identity
    IdentitiesOnly yes
    UserKnownHostsFile /code-ssh/known_hosts
```

Den echten Hostschlüssel außerhalb der Verbindung verifizieren und in
`known_hosts` hinterlegen. StrictHostKeyChecking, BatchMode und abgeschaltete
Agentweiterleitung werden erzwungen. Der angegebene entfernte Ordner muss bereits
existieren, dem Buildbenutzer gehören und Modus 0700 haben.

Jeder Befehl erhält eine neue private Kopie der aktuellen Projektdateien. Ausgabe
streamt zurück; Rückgabecode und resultierende Dateihashes werden geprüft. Neue
Dateien, Binärdateien und Löschungen kommen zurück. Lokale parallele Änderungen
werden erhalten; widersprüchliche Dateien liegen unter `.lumen-results/<id>/`
zur Prüfung. Konflikte liefern Code 124, Übertragungs-/SSH-Fehler Code 125,
Abbruch Code 130. Andere Rückgabecodes stammen vom tatsächlichen Projektbefehl.
Nach dem Job werden dessen temporäre Dateien entfernt. Abbruch oder SSH-Abbruch
beendet die entfernte Prozessgruppe; absichtlich aus der Gruppe ausgebrochene
Daemonprozesse sind Aufgabe der begrenzten Buildumgebung des Betreibers.

Pro Transfer gelten 512 MiB reguläre Dateibytes und 100.000 Archiveinträge;
Überschreitungen brechen ausdrücklich ab. Temporäre Übertragungsdateien liegen
im Code-Datenspeicher bzw. dem entfernten Build-Ordner, nicht auf der Systemdisk.
Es gibt noch keinen inkrementellen Paketcache. Ein laufender HTTP-App-Server
bindet auf `127.0.0.1:$PORT`; nur die ausdrücklich zugewiesenen Projektports werden
über SSH zur privaten Vorschau weitergeleitet. Der SSH-Benutzer benötigt TCP-Forwarding.
Keine zusätzlichen `LocalForward`-/`RemoteForward`-Einträge in dieser dedizierten SSH-Konfiguration verwenden.
Gespeicherte Apps ändern ihr Ausführungsziel dadurch nicht automatisch.

Ein beliebiger MCP ist noch kein Ausführungsziel. Er muss verifizierbaren
Dateitransfer, Prozessstart/-abbruch, Ausgabe und Rückgabecodes anbieten. Der
SSH-Weg behauptet keine generelle MCP-Kompatibilität.


## MCP-Programme auf dem SSH-Ziel

Eine Zieldefinition darf zusätzlich einen `mcp`-Katalog enthalten, zum Beispiel:

```json
"mcp": {
  "project-tools": {
    "title": "Meine Projektwerkzeuge",
    "command": ["/opt/mcp/bin/project-tools", "--stdio"]
  }
}
```

Dies ist ein Ausschnitt innerhalb der Zieldefinition. Keine Zugangsdaten in
Argumente schreiben. Die Programme liegen auf dem Buildrechner und benutzen dort
ihre geschützte Konfiguration. Der Nutzer wählt sie unter **Build & Test** einzeln
für dieses Code-Projekt aus. Die Auswahl eines Rechners aktiviert keine Programme.

Im Bauen-Modus erhält OpenCode die normalen MCP-Werkzeuge, Ressourcen und Prompts.
Die SSH-Prozesse laufen nur auf dem ausgewählten Ziel, nie auf API/Worker. Ihre
Lebensdauer ist an den aktuellen Auftrag gebunden; verlorene Worker-Verbindungen
werden nach spätestens 120 Sekunden ohne Lebenszeichen geschlossen. Entzug oder
Änderung des Ziels beendet bestehende Verbindungen. MCP-Sampling, Elicitation und
Subscriptions sind in dieser Brücke nicht freigegeben; sie werden nicht vorgetäuscht.

## Private Browser-Vorschau

Die Serververwaltung setzt `LUMEN_CODE_PREVIEW_ORIGIN=https://preview.example.invalid`
auf API/Worker. Für `*.preview.example.invalid` sind DNS, ein gültiges TLS-Zertifikat
und ein ausschließlich zum nativen Lumen-Backend (`lumen-proxy-api:8090`) leitender
Reverse Proxy erforderlich; er reicht den `Host` und WebSocket-Upgrades unverändert durch.
Diese Adresse darf nicht die Anmeldeadresse sein. Sie wird nicht zur Lumen-Webseite
weitergeleitet. Idealerweise verwendet die Vorschau eine eigene registrierte Domain.

Jedes geöffnete Vorschaufenster bekommt einen zufälligen eigenen Hostnamen. Deshalb
teilen zwei Projekte weder Origin noch Cookies. Ein einmaliger Startlink gilt 60
Sekunden; die anschließende HttpOnly-/Secure-Host-Cookie-Freigabe höchstens 15 Minuten.
Jede Anfrage prüft zusätzlich die ursprüngliche Lumen-Sitzung, das Konto und die
aktuellen Projekt-/Geräterechte. Abmelden, Archivieren oder Rechteentzug beendet den
Zugriff. Lumen-Cookies, Runtime-Zugang und SSH-Schlüssel werden nicht zur App geleitet.

**Statische Dateien** öffnet `index.html` und relative Assets aus der Prüffassung.
**Laufender App-Server** leitet HTTP und WebSockets über denselben privaten Tunnel
zum Hauptport (`$PORT`) des gewählten SSH-Ziels weiter. Startbefehl zuvor im Code-Chat
oder Terminal ausführen. Damit funktionieren auch Live-Aktualisierungen etwa mit Vite.
Der Reverse Proxy muss WebSocket-Upgrades unverändert zur API weiterleiten.
WebSockets benötigen die eigene Vorschau-Origin und dieselbe Cookie-Freigabe;
sie prüfen Rechte bei jeder Nachricht und im Leerlauf jede Sekunde. Text, Binärdaten
und ausgehandelte Unterprotokolle bleiben erhalten. Pro API-Prozess sind höchstens
32 Verbindungen und Nachrichten bis 1 MiB zulässig; Warteschlangen sind begrenzt.
Externe CDN-Ressourcen bleiben durch die Vorschau-CSP gesperrt.
Ohne diese Betreiber-Einrichtung zeigt die Oberfläche die fehlende Voraussetzung;
sie verwendet keinen unsicheren Ersatz auf der Lumen-Anmeldeadresse.


## Erhaltene Veröffentlichungen

Statische veröffentlichte Apps starten keinen Hilfs-Webserver mehr. Bei alten
Veröffentlichungen wird ausschließlich der früher automatisch gespeicherte
Standardbefehl als statische Vorschau gelesen. Dies ist ein begrenzter Leser für
vorhandene Einträge; Datensätze und Dateiversionen werden nicht migriert oder
überschrieben. Andere ausdrücklich gespeicherte Startbefehle benötigen weiterhin
ein gewähltes SSH-Ziel. Der alte, in der festen Laufzeit nicht mehr ausführbare
native WebSocket-Proxy ist entfernt. Der neue private Browsertransport benutzt
die aktuelle Vorschaufreigabe; direkte statische Vorschauen öffnen keine WebSockets.

### Inkrementeller SSH-Transfer

Jede Nutzer-/Projekt-/Zielkombination erhält eine eigene markierte private `lumen-project-<hash>`-Kopie unter dem freigegebenen Buildordner. Vor Ausführung und Rückgabe werden Inhaltsmanifeste abgeglichen; unveränderte Bytes werden nicht erneut übertragen. Damit bleiben auch vorhandene Abhängigkeitsdateien erhalten. Ein Lockfilewechsel wird als Inhaltsänderung übertragen; erforderliche Installationsbefehle wählt weiterhin das Projekt bzw. OpenCode, sie werden niemals aufgrund eines Caches als erledigt behauptet. Grenzen bleiben 512 MiB/100.000 Dateien je Projekttransfer. Nur markierte, nicht aktive eigene Caches werden nach sieben Tagen bzw. oberhalb von 32 Kopien bereinigt. Es gibt keinen Zugriff auf fremde Cache-Verzeichnisse und keine Containerverwaltung.


## Geschützte Erstregistrierung in der Oberfläche

Unter **Einstellungen → Server → Code-Buildrechner** kann eine vollständige
Serververwaltungssitzung einen neuen Rechner vorbereiten, prüfen, für genau ein
aktives Lumen-Konto freigeben und widerrufen. Geräte-/App-Sitzungen und normale
Konten erhalten diese Rechte nicht. Es ist keine Datenmigration erforderlich.

Der Betreiber gibt Host, Port, unprivilegiertes SSH-Konto, privaten Buildordner
und einen unabhängig geprüften öffentlichen Hostschlüssel an. Lumen erzeugt
einen eigenen Ed25519-Zugangsschlüssel. Nur dessen öffentlicher Teil wird zur
Installation in `authorized_keys` angezeigt. Die Konfiguration liegt unter
`LUMEN_CODE_ROOT/.ssh-targets`, Modus0700/0600; private Schlüssel sind mit einem
aus der privaten Laufzeit-Capability abgeleiteten Schlüssel authentifiziert
verschlüsselt. Laufzeit-Capability und verschlüsselte Konfiguration gehören zum
geschützten Wiederherstellungsbestand. Eine Rotation der Capability muss diese
Schlüssel berücksichtigen; sie sind nicht ohne ihren bisherigen Schlüssel lesbar.

Im selben Verzeichnis und mit demselben Schlüsselschutz liegen die SSH-Zugänge der App
[Infrastruktur](../docs/infrastructure.md) (`infra-…`). Sie sind kein Buildrechner: Ein
Code-Projekt kann sie nicht als Ausführungsziel wählen, und über sie läuft je Aufruf nur ein
einzelner, vom API-Prozess geprüfter Lesebefehl.

SSH erhält Schlüssel, Known-Hosts und Konfiguration über versiegelte anonyme
Linux-RAM-Dateien. Keine privaten Schlüssel in Projektdateien, Umgebungsvariablen,
API-Antworten oder temporären Plattendateien. Der vorhandene Landlock-/seccomp-
Prozessschutz sperrt Projektprozessen den Zugriff auf Controllerdateien und FDs.
Jede Freigabe prüft erneut den gepinnten Hostschlüssel, das Konto und den
Buildordner; Root-Konten werden abgewiesen. Es wird kein fremder Host automatisch
akzeptiert. Ein Hostwechsel erfordert eine neue Registrierung.

Widerruf entfernt die Konfiguration und beendet zugehörige laufende Projekte.
Der Betreiber entfernt danach auch den öffentlichen Zugangsschlüssel auf dem
Buildrechner; die lokale Freigabe ist keine Fernlöschung von `authorized_keys`.

## Interaktive Browsersteuerung

Gespräche und Lumen Code können einen eigenen Playwright-MCP-Browser auf einem
freigegebenen SSH-Rechner öffnen. Der Browser läuft außerhalb von API/Worker;
Lumen erstellt keine zusätzlichen Projekt-Container. In Code ist die Bedienung
nur im Modus **Bauen** verfügbar.

1. Ein eigenes unprivilegiertes Betriebssystemkonto verwenden. Dessen Datei- und
   Netzwerkrechte sind die Grenze für Browser und MCP; ein Profil ist keine
   Betriebssystem-Sandbox. Keine persönlichen Browserprofile bereitstellen.
2. Auf diesem Rechner Node >= 18, npm sowie die Betriebssystemabhängigkeiten von
   Playwright Chromium bereitstellen. `deploy/browser/install.sh` zusammen mit
   `start.sh`, `package.json` und `package-lock.json` kopieren und ausführen:
   `./install.sh /home/lumen/lumen-browser`. Die Sperrdatei bindet Playwright MCP
   0.0.84 und seine Abhängigkeiten. Installationen erfolgen einmalig, nicht bei
   jedem Modellaufruf. Der Starter aktiviert die Chromium-Sandbox ausdrücklich.
3. In Einstellungen → Build & Test den vorhandenen, geprüften SSH-Rechner wählen.
   Unter **Browsersteuerung** den absoluten Starterpfad eintragen und freigeben.
   Der Zugang gilt ausschließlich für das diesem Rechner zugeordnete Lumen-Konto.
4. In Gespräch oder Code **Browser** öffnen. Start, aktuelle Ansicht, Übernahme
   und Beenden verwenden denselben Serverzugang wie die Werkzeuge des Modells.
   Zum Anmelden zuerst übernehmen. Eingaben erfolgen unmittelbar in dieser
   Sitzung und werden nicht in den Chat-/Werkzeugverlauf geschrieben. Vault kann
   separat geöffnet werden; automatische Passwortweitergabe ist nicht enthalten.

Jede Sitzung hat ein isoliertes, kurzlebiges Profil und ein privates temporäres
Ausgabeverzeichnis (16 MiB). Reguläres Beenden entfernt dieses Verzeichnis.
Nach hartem Rechnerabsturz können `session.*`-Verzeichnisse verbleiben; nur nach
Prüfung, dass keine zugehörige Sitzung läuft, löschen. Profile werden weder
exportiert noch zwischen Lumen-Konten geteilt. 20 Minuten Inaktivität beenden
Sitzungen; bloßes Anzeigen verlängert sie nicht. Es gelten höchstens drei
Sitzungen pro Konto und zwölf insgesamt. Ein geänderter/widerrufener SSH-Zugang
beendet zugehörige Sitzungen. Eine unbekannt ausgegangene Aktion wird unter
identischer Aufrufkennung nicht wiederholt.


### Browser auf einem verbundenen Lumen Desktop

Unter **Lumen Desktop → Serververbindung → Browsersteuerung auf diesem Desktop**
einmal einschalten. Die Einrichtung lädt das fest gepinnte Playwright MCP und
Chromium. Node.js (ab 20), npm und bubblewrap müssen installiert sein.
Die bestehenden Geräteschlüssel bleiben der einzige Verbindungszugang. Ein
zusätzlicher Serverport oder SSH-Zugang auf diesem Desktop ist nicht erforderlich.
Der verbundene Desktop erscheint vor eingerichteten SSH-Browserrechnern in der
Auswahl. Die Auswahl gilt für eine Sitzung; Verbindungsabbruch wechselt den Rechner
nicht und wiederholt keine unbestätigte Aktion.

Die Freigabe ist lokal abschaltbar und als Gerätefähigkeit `browser` widerrufbar.
Der Connector meldet sich ausgehend über `/bridge/browser/poll` und antwortet über
`/bridge/browser/reply`. Die Laufzeit hält nur flüchtige, kontogebundene Mailboxen;
Geräterechte werden beim Auftrag und bei der Antwort erneut geprüft. Alte
Verbindungen und Sitzungen sind nach Neustarts ungültig. Es gibt keine Datenmigration.

Auf Desktop läuft jede Sitzung in bubblewrap mit frischem `/tmp`, leerem Home,
bereinigter Umgebung und nur lesbarer Laufzeit/Systembibliotheken. Persönliche
Browserprofile, Dateien, SSH-Agent und Desktop-Sockets werden nicht eingebunden.
Netzzugriff bleibt für Browseraufgaben verfügbar. Die Browseransicht mit manueller
Übernahme ist dieselbe wie beim SSH-Rechner. Der Chromium-Sandbox bleibt aktiv.
