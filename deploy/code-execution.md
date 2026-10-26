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
eigenem Server benötigen weiterhin ein externes Ziel; ein entsprechender
Vorschautunnel ist noch nicht eingerichtet.

Prozessausgaben externer Jobs liegen unter jobs/build bzw. jobs/plan, getrennt von
Projektdateien und Gesprächsprofilen. LUMEN_CODE_LOG_BYTES (Standard16MiB) und
LUMEN_CODE_LOG_RETENTION_DAYS (StandardsiebenTage) begrenzen aufbewahrte Ausgaben.
Archivieren/Widerruf beendet die zugehörigen Prozesse. Ein Dienstneustart startet
keine alten Befehle neu. Der Betreiber dimensioniert den festen Code-Dienst passend
für seine gleichzeitig geöffneten Engines; keine dynamischen Projektcontainer.

## Externe Builds und Tests über SSH

Ein Code-Projekt kann unter **Build & Test** ein freigegebenes SSH-Ziel auswählen.
Normale OpenCode-Shellbefehle und die Prozessansicht verwenden dasselbe Ziel.
Die eingeschränkte OpenCode-Engine bleibt auf Lumen Server. Planung liest die lokale Projektkopie;
Remote-Shellbefehle sind im Planmodus gesperrt. Ein nicht erreichbares oder
widerrufenes Ziel erzeugt einen Fehler, keinen lokalen Ersatzlauf.

Der Betreiber richtet einen eigenen unprivilegierten SSH-Buildbenutzer pro
Lumen-Nutzer ein. Dieser Benutzer darf ausschließlich die dafür vorgesehene
Buildumgebung erreichen: Projektbefehle haben dessen volle Rechte. Keine privaten
Dateien, Serververwaltungsschlüssel oder produktiven Zugänge dort hinterlegen.
Der eigene Build-Datenträger braucht eine passende Speicher-/Prozessbegrenzung.
Auf dem Ziel werden OpenSSH, Python 3.11+ und `/bin/sh` benötigt; keine Docker-
Laufzeit, kein Lumen-Dienst und kein dauerhaft installierter Agent.

Im **Code-Dienst**, ausschließlich dort, `LUMEN_CODE_SSH_TARGETS` auf eine private
JSON-Datei setzen. Schlüssel und SSH-Konfiguration schreibgeschützt außerhalb von
`/code-projects` einbinden, z. B. als Kubernetes Secret mit Dateirechten 0400 und
passendem `runAsUser`/`fsGroup`. Niemals in ein Projekt, Image oder Repository
kopieren. Für die SSH-Verbindung wird kein Passwort im Modell oder Browser
gespeichert. Dieser erste SSH-Weg verwendet die geschützte Betreiber-Konfiguration;
er ist noch keine Vault-Oberfläche zur Einrichtung eigener SSH-Schlüssel.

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
Es gibt noch keinen inkrementellen Paketcache. Das SSH-Ziel ist für Builds und
Tests; die integrierte App-Vorschau bleibt dort ausdrücklich nicht verfügbar.
Gespeicherte Apps ändern ihr Ausführungsziel dadurch nicht automatisch.

Ein beliebiger MCP ist noch kein Ausführungsziel. Er muss verifizierbaren
Dateitransfer, Prozessstart/-abbruch, Ausgabe und Rückgabecodes anbieten. Der
SSH-Weg behauptet keine generelle MCP-Kompatibilität.
