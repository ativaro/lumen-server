# Lumen Server

**Wir bauen ein System, das für dich arbeitet.**

Lumen hilft dir, Informationen wiederzufinden, Inhalte zu verstehen und Vorhaben voranzubringen. Du beschreibst, was du brauchst. Lumen nutzt die Inhalte, die du freigibst, und hilft beim nächsten Schritt. Du bestimmst, worauf es zugreifen und welche Aktionen es ausführen darf.

**Lumen Server ist die gemeinsame Basis dieses Systems.** Hier kommen deine Gespräche, Projekte, Notizen und Dateien zusammen. Lumen kann damit arbeiten und Aufgaben weiterführen, während dein Browser geschlossen ist. Du betreibst den Server selbst und öffnest ihn im Browser oder verbindest Lumen Mobile. Dafür brauchst du keinen Lumen Desktop.

Die drei Teile ergänzen sich:

| Teil | Wofür du ihn nutzt |
| --- | --- |
| **Lumen Server** | Deine Inhalte und Produktiv-Apps im Browser; Aufgaben, die im Hintergrund weiterlaufen. |
| **Lumen Mobile** | Unterwegs auf freigegebene Inhalte zugreifen, Gedanken festhalten und Gespräche fortsetzen. |
| **Lumen Desktop** | Deinen Linux-Computer einbinden: lokale Dateien, Programme und Systemfunktionen mit Lumen verbinden. |

**Lizenzen:** Lumen Server (dieses Repository) steht unter [AGPL-3.0-only](LICENSE). Lumen Desktop steht unter GPL-3.0-only und liegt öffentlich unter [github.com/ativaro/lumen](https://github.com/ativaro/lumen). Lumen Mobile ist eine eigene App unter der Lumen-EULA und nicht Teil dieses Repositorys.

Zum Beispiel: Du sammelst Unterlagen für einen Umbau in einem Projekt, fragst Lumen nach einer Zusammenfassung und hältst die nächsten Schritte als Aufgaben fest. Später kannst du auf dem Handy weitersehen. Welche Inhalte und Aktionen dort verfügbar sind, bestimmen die Freigaben und der Funktionsumfang der jeweiligen App.

> **Aktueller Stand:** Der Quellcode von Lumen Server ist öffentlich und steht unter [AGPL-3.0-only](LICENSE). Für alle offen steht der Weg, den Server selbst zu bauen und zu starten: `./lumen install --build` (siehe [Installation](#installation)). Vorgebaute Containerpakete und eine zugehörige Image-Registry gibt es nur über einen privaten Zugang; dieses Angebot wird noch nicht öffentlich bereitgestellt. Lumen Mobile ist eine eigene App und nicht Teil dieses Repositorys; sie wird noch nicht öffentlich angeboten. Preise und künftige Angebote sind nicht festgelegt.

## Installation

### Selbst bauen und mit einem Befehl starten

Im geklonten Repository auf einem Linux-x86_64-Host mit mindestens zwei Prozessorkernen, AVX2, Linux-Kern 6.12 oder neuer, Docker Engine, Docker Compose und Docker Buildx (Ubuntu: `docker-buildx`):

```sh
./lumen install --build
```

Vor dem Bauen prüft der Installer Prozessorkerne, AVX2 und den Linux-Kern. Er zeigt den freien Docker-Speicher, baut
die Lumen-Images und richtet Datenbank, Schlüssel und Datenordner ein. Nach
erfolgreicher Prüfung öffnet er die Ersteinrichtung unter **http://localhost:18080**.
Auf einem Server ohne grafische Sitzung zeigt er stattdessen den privaten Link.
Eine private Registry, Python/Node auf dem Host und manuelle `.env`-Dateien sind
für diesen Weg nicht nötig. Daten liegen standardmäßig unter
`~/.local/share/lumen-server/instance`; mit `--directory` ist der Ort wählbar.
`--no-open` verhindert den Browserstart.

`localhost` erreicht nur der Server selbst. Für Browser auf anderen Geräten die
Webadresse gleich beim ersten Aufruf angeben, zum Beispiel mit der IP-Adresse des
Servers: `./lumen install --build --origin https://192.168.1.20`. Das Zertifikat
stellt Lumen dann selbst aus, `--email` bleibt weg. Die Webadresse lässt sich später
nicht ändern: Gib dem Server im Router eine feste IP-Adresse.

Für einen vorhandenen Kubernetes-Cluster gibt es denselben Einstieg mit
`--kubernetes`; Details und weitere Betriebsbefehle stehen in der
[Installationsanleitung](deploy/container/README.md).

### Vorgebautes Containerpaket (noch nicht öffentlich angeboten)

Dieser Weg setzt ein privates Paketangebot voraus (Konto, Lesetoken und Container-Registry), das noch nicht öffentlich ist. Für alle anderen gilt der Weg oben: `./lumen install --build`. Die folgenden Schritte beschreiben den Betreiberweg für alle, die einen privaten Zugang bereits haben.

Das vorbereitete Paket enthält feste, geprüfte Container-Images. Du musst weder Python noch Node installieren und keinen Quellcode bauen.

Du brauchst:

- Einen **Linux-Server mit x86_64-Prozessor und mindestens zwei Kernen**, Docker Engine und Docker Compose sowie Zugriff auf den lokalen Docker-Dienst.
- Einen passenden Kernel für die KI-Abschirmung (**Landlock ABI 6 oder neuer**) und **AVX2** für die enthaltene lokale Bedeutungssuche. Der Installer prüft diese Fähigkeiten.
- Einen dauerhaft verfügbaren lokalen Datenordner und ausreichend Platz für Docker, Updates und eigene Inhalte. Allein das API-Image belegt entpackt ungefähr **5,7 GiB**. Die Bedeutungssuche verwendet gemeinsam für alle Konten ungefähr **500 MiB RAM**; weitere Dienste und Aufgaben brauchen zusätzlichen Speicher.
- Das privat bereitgestellte Containerpaket und Zugang zur zugehörigen Image-Registry (beides wird noch nicht öffentlich angeboten). ARM und Rootless Docker sind für dieses Paket noch nicht freigegeben.

**1. Einmaligen privaten Zugang vorbereiten.** Für eine eigene Serverinstallation benötigst du ein persönliches Forgejo-Konto mit Leserechten auf Repository und Containerpakete sowie einen Lesetoken. Wer einen bestehenden Lumen Server verwendet, braucht nur dessen Adresse und eine Einladung.

**2. Eine Zeile ausführen.** Der [private Installationsstart](docs/private-install.md) enthält den kopierbaren Befehl. Er lädt den festgelegten Installer und das geprüfte Paket, übernimmt die Registry-Anmeldung vorübergehend und startet die Container. Docker Engine und Compose müssen bereits installiert sein.

Der Assistent fragt nach Webadresse, Datenordner und optional einer E-Mail-Adresse für ein öffentliches HTTPS-Zertifikat. Der gewählte Datenordner muss bei der ersten Einrichtung leer sein. Schlüssel und Daten werden dort einmalig angelegt und bei späteren Starts beibehalten.

`localhost` ist nur auf dem Server selbst erreichbar. Für Browser und Mobilgeräte auf anderen Geräten brauchst du eine erreichbare HTTPS-Adresse: eine eigene Domain oder die IP-Adresse des Servers, etwa `https://192.168.1.20`. Bei einer eigenen Domain müssen DNS und der gewählte HTTPS-Port zum Server zeigen. Bei einer IP-Adresse oder internen Adresse (E-Mail leer lassen) verwendet Lumen eine lokale Zertifizierungsstelle. Exportiere deren **öffentliches** Zertifikat und vertraue ihm auf deinen Geräten:

```sh
~/.local/share/lumen-server/lumen certificate > lumen-server-ca.crt
```

**3. Im Browser einrichten.** Öffne den nach dem Start angezeigten geschützten Einrichtungslink. Lege dein eigenes Konto mit einer langen Passphrase an. Der Link ist nur für dich bestimmt; nach dem ersten Administratorkonto ist diese Ersteinrichtung gesperrt.

**4. Lumen vorbereiten.** Der Browser führt dich durch KI-Anbieter, Speicher und Geräte. Du kannst Schritte später ergänzen. Für KI-Antworten brauchst du einen erreichbaren Anbieter und ein verfügbares Modell; Anbieterzugänge und mögliche Nutzungskosten sind von Lumen getrennt. Zusätzlicher Speicher für Tresore und Gerätesicherungen wird ausdrücklich eingerichtet.

Die vollständige Anleitung einschließlich interner HTTPS-Adressen, Betreiberkonfiguration und Fehlersuche steht unter [Containerpaket installieren und betreiben](deploy/container/README.md).

### Kubernetes

Die Lumen-Images lassen sich direkt aus diesem Repository bauen,
ohne Zugang zu einer Lumen-Registry. Das
[Helm-Chart mit Bau-, Secret-, Ingress- und Installationsanleitung](deploy/charts/lumen-server/README.md)
paketiert API, Worker, Web, Code, PostgreSQL und Backups für eine eigene neue
Kubernetes-Installation. Die Standardwerte passen zu den selbst gebauten Images;
Installationsschlüssel werden beim ersten Start erzeugt und bleiben erhalten.
Ein anpassbares Argo-CD-Beispiel liegt ebenfalls bei.
Bestehende Serverdaten werden dabei nicht automatisch übernommen.

### Geräte verbinden

**Lumen Mobile:** Verwende die App Lumen Mobile (eine eigene App, nicht Teil dieses Repositorys; sie wird noch nicht öffentlich angeboten) und die mobile Geräteanmeldung deines Servers. Bestätige die Zuordnung und prüfe die freigegebenen Bereiche. Die App bekommt nur ihre eigenen Geräteberechtigungen; eine Verbindung schaltet nicht sämtliche Serverfunktionen frei. [Mobile-Freigaben](docs/mobile-access.md).

**Lumen Desktop:** Öffne im Server **Geräte → Gerät hinzufügen**, gib einen Namen ein und wähle **In Lumen Desktop öffnen**. Prüfe Serveradresse, Konto und Rechte im nativen Dialog und bestätige die Verbindung. Die Anfrage gilt fünf Minuten und ist einmalig. Der Verbindungsdienst arbeitet danach auch bei geschlossenem Desktopfenster weiter. [Geräte verbinden, wiederverbinden und trennen](docs/device-disconnection.md).

Für die eigenständige Nutzung im Browser ist kein verbundenes Gerät erforderlich.

## Was du mit den Apps machen kannst

### Lumen – Gespräche und Hilfe mit deinen Inhalten

Frage in deinen eigenen Worten, lasse dir ausgewählte Unterlagen erklären oder entwickle einen Text weiter. Du kannst Gespräche fortsetzen und Dateien als Kontext auswählen. Lumen kann passende freigegebene Notizen und Dokumente finden, den Stand eines Projekts nachsehen, Wetterinformationen abrufen und Änderungsvorschläge vorbereiten.

Die Antwort hängt vom eingerichteten Modell ab. Der Assistent bekommt keinen pauschalen Zugriff auf alle Kontoinhalte oder deinen Computer. Änderungen und externe Aktionen folgen den Berechtigungen und Bestätigungen des jeweiligen Werkzeugs. Ergebnisse und ausgeführte Schritte bleiben im Gespräch beziehungsweise Auftragsverlauf nachvollziehbar. [Verfügbare Assistentenwerkzeuge](docs/assistant-tools.md).

### Lumen Projekte – aus Unterlagen werden nächste Schritte

Ein Projekt bringt ausgewählte Notizen, Dateien, Gespräche und Aufgaben zu einem Vorhaben zusammen. Du kannst manuelle Aufgaben abhaken, Notizen und Fälligkeiten ergänzen, persönliche Erinnerungen setzen und bei Bedarf vorhandene Code-Aktionen ausdrücklich starten. Verknüpfte Quellen und Ergebnisse bleiben beim Projekt erreichbar.

Unter **Analysen & Recherchen** startest du einen Auftrag in eigenen Worten. Vergleiche alle freigegebenen Projektquellen oder wähle bis zu 20 gezielt aus. Das laufende Ergebnis öffnet sich als Projektgespräch; abgeschlossene Ergebnisse sind auch unter Quellen verfügbar. Recherche darf zusätzlich öffentliche Webseiten suchen und lesen. Die Websuche ist unabhängig vom gewählten OpenCode-Modell und dessen Anbieter: Sie verwendet denselben schlüssellosen Exa-MCP-Suchdienst wie der vorhandene Desktop-Suchweg. Nur die öffentliche Suchanfrage und Ergebnisgrenzen werden übertragen, keine Modellzugangsdaten oder privaten Projektquellen. Der Suchdienst hat eigene Verfügbarkeits- und Kontingentgrenzen; bekannte HTTPS-Quellen bleiben unabhängig davon lesbar. Protokoll und Zugang sind in der [Exa-MCP-Dokumentation](https://exa.ai/docs/get-started/exa-mcp) beschrieben.

Projekte können mit anderen Konten geteilt werden. Originale behalten ihre eigenen Freigaben: Wer ein Projekt sehen darf, bekommt damit nicht automatisch Zugriff auf jede verknüpfte private Datei. Ein Projekt wählt auch keinen globalen Arbeitsbereich für andere Apps aus. [Projekte und Aufgaben](docs/projects.md).

### Lumen Notes – Gedanken festhalten und gezielt wiederverwenden

Schreibe und bearbeite Notizen mit strukturiertem Text, Listen und Tabellen. Sammlungen, Tags und Suche helfen beim Ordnen. Gleichzeitige Änderungen werden erkannt, statt einen fremden Stand unbemerkt zu überschreiben.

Pro Notiz entscheidest du, ob Lumen sie für KI-Aufgaben verwenden darf. Synchronisation und KI-Freigabe sind getrennte Entscheidungen. Notizen können als Projektquellen dienen. Der aktuelle Lumen Desktop öffnet dieselbe Server-App; er führt dafür keine zweite lokale Notizsammlung. Ältere Notizabgleiche besitzen eigene Regeln für Konflikte und lokale Entwürfe. [Lumen Notes](docs/wissen.md) · [Älterer Notizabgleich](docs/note-sync.md).

### Lumen Gedächtnis – bewusst merken lassen

Bestätigte Erinnerungen halten Informationen fest, die Lumen später berücksichtigen darf. Sie bleiben von normalen Notizen getrennt und können eingesehen und verwaltet werden. Lern- und Übernahmefunktionen werden ausdrücklich eingestellt.

Die lokale Bedeutungssuche findet passende gespeicherte Inhalte auch bei anderer Wortwahl. Sie ist in den unterstützten Serverimages enthalten und wird gemeinsam im Speicher gehalten. Das Suchmodell aktiviert keine neuen Datenfreigaben und ersetzt nicht das KI-Modell für Antworten. [Gedächtnis und Lernen](docs/memory/README.md) · [Bedeutungssuche](docs/memory/installation.md).

### Lumen Drive – Dateien an einem gemeinsamen Ort

Lade Dateien hoch, organisiere sie in Ordnern, finde sie wieder und öffne oder lade sie herunter. Versionsstände helfen, Änderungen nachzuvollziehen und ältere Inhalte wiederzuverwenden. Ausgewählte Dateien lassen sich mit Projekten verknüpfen oder für eine KI-Aufgabe verwenden.

Ein verbundener Desktop kann ausdrücklich ausgewählte Ordner abgleichen. Das öffnet nicht die gesamte Festplatte für den Server. Von der Administration freigegebene Server- und NAS-Verzeichnisse können lesend eingebunden werden. **Synchronisation ist kein Backup.** [Drive, Ordnerabgleich und Berechtigungen](docs/drive-sync.md).

### Lumen Photos – Bilder und Videos übersichtlich sammeln

Wähle ein Verzeichnis aus Drive als Fotobibliothek, importiere Aufnahmen und organisiere sie in Alben. Die Bibliothek bietet Vorschauen, Suche und Detailansichten sowie Funktionen für Duplikate, Orte und Bildanalysen. Ein persönlicher gesperrter Ordner ist separat verschlüsselt.

Vorschauen entstehen auch bei geschlossenem Photos. Sind die lokalen Fotomodelle eingerichtet, läuft auch die Erkennung von Personen und Motiven im Hintergrund weiter. Die automatische Erkennung ist für aktivierte Bibliotheken standardmäßig eingeschaltet und lässt sich je Bibliothek in den Photos-Einstellungen ausschalten. Gesperrte Fotos bleiben ausgeschlossen. Entdecken zeigt den Fortschritt und einzelne fehlgeschlagene Analysen zum erneuten Versuchen; automatische Fehlerwiederholungen sind begrenzt. Bereits korrigierte Zuordnungen bleiben erhalten.

Unterstützt werden neben JPEG und PNG unter anderem HEIC/HEIF, WebP, AVIF, JPEG XL, verschiedene RAW-Formate und Videoformate. Ob ein Video direkt abspielt, hängt auch vom Browser und seinen Codecs ab. RAW-Dateien erhalten Vorschauen; Lumen ist kein vollständiger RAW-Entwickler. Die vorhandene Bildbearbeitung ist auf JPEG/PNG begrenzt. Analyse- und Modellfunktionen benötigen ihre jeweiligen eingerichteten Komponenten.

### Lumen Reader – Dokumente lesen und Stellen festhalten

Öffne PDFs mit Seitenwechsel und Zoom, lies verfügbaren Text und speichere wichtige Seiten oder Textstellen. Die Markierungen bleiben mit der konkreten Dateiversion verknüpft; das Original wird nicht verändert. Auch andere unterstützte Inhalte lassen sich aus Drive öffnen.

Word (DOCX/DOCM), Excel (XLSX/XLSM), PowerPoint (PPTX/PPTM) und OpenDocument
(ODT/ODS/ODP) öffnen als Inhaltsansicht mit Dokumentteilen, Tabellenblättern und
Folien. Lange Inhalte lassen sich abschnittsweise weiterlesen. Die Anzeige verwendet
den gemeinsamen isolierten Serverleser, ohne Modellaufruf. Office-Layout und
Diagramme werden nicht nachgebildet, Formeln nicht berechnet und Makros nicht ausgeführt.

Die KI-Lesewerkzeuge können PDFs, Scans, moderne Office-/OpenDocument-Dateien und Rasterbilder als Quellen lesen. Sie verwenden lokale OCR und liefern Seiten-/Zellbelege; ein bildfähiges konfiguriertes Modell kann tatsächliche Seitenansichten prüfen. Das verändert weder Originale noch deren Textebene. Dateien mit erforderlichem Öffnungspasswort bleiben geschützt. [Dokumentenlesen und Grenzen](docs/document-reading.md), [Reader](docs/apps.md#reader).

### Lumen Compose – Texte übersetzen und überarbeiten

Übersetze Texte, formuliere sie um oder lasse nur Fehler korrigieren. Gib Zielsprache, Stil und Wunsch in eigenen Worten an. Der Auftrag speichert Status und Ergebnis; du kannst es kopieren oder als Datei weiterverwenden.

Die Qualität und unterstützten Sprachen hängen vom gewählten Modell ab. Eine Textübersetzung erhält nicht automatisch das Layout eines ganzen PDF-Dokuments. [Textverarbeitung](docs/apps.md#translate).

Für PDF-Dokumente ist zusätzlich ein eigener Verarbeitungsweg mit Vorschau und Layoutbericht im Quellcode vorhanden. Er benötigt gesonderten Verarbeitungsspeicher und eigene Provider-/Auslieferungsprüfungen; daraus folgt noch keine allgemeine Freigabe für jeden installierten Server. [PDF-Vertrag und Grenzen](docs/apps.md#translate).

### Lumen Inbox und Kalender – Nachrichten und Termine bearbeiten

Post, Kalender, Aufgaben, Kontakte, Regeln, Konten und Einstellungen verwenden eine gemeinsame Panorama-Oberfläche. Nachrichten lesen, beantworten, weiterleiten, mit Anhängen prüfen und bewusst sofort oder später versenden. **Gesendet wird erst nach deiner ausdrücklichen Freigabe der konkreten Version.** Mailregeln und optionale Hinweise arbeiten im Hintergrund; Lumen-Analysen bleiben Vorschläge.

Native Lumen-Kalender können mit angemeldeten Lumen-Nutzern zum Ansehen oder Bearbeiten geteilt werden. Termine werden erst nach Annahme der Einladung sichtbar. Tag/Woche/Monat/Agenda, Einzel-/Folgeserien, Erinnerungen, Suche, freie Zeiten und ein wiederherstellbarer Papierkorb sind vorhanden. Google/Microsoft mit eigener Kalenderfreigabe und generisches CalDAV verwenden dieselbe Übersicht; externe Serien und Einladungen bearbeitest du im ursprünglichen Kalender. Quellenübergaben zu Reader, Drive, Notes, Projekten und Gesprächen erklären Kopie und Link und behalten die jeweiligen Rechte. [Inbox und Grenzen](docs/inbox.md) · [Kalender](docs/calendar-contract.md).

### Lumen Code & Automation – eigene Helfer und Abläufe

Die Sammlung zeigt Titel, Beschreibung, Projekt und Status zusammen. Lange Titel bleiben auch in schmalen Fenstern lesbar; **Beschreibung anzeigen** öffnet den vollständigen Text. Ein Klick auf den Titel oder **Öffnen** führt zum Eintrag. Werkzeuge, Automationen, Zeitpläne/Routinen und Code-Projekte behalten ihre jeweiligen Erstellungs- und Bearbeitungsansichten.

Speichere wiederverwendbare Anweisungen als Werkzeuge, erstelle kleine Apps oder stelle Abläufe aus vorhandenen Bausteinen zusammen. Ein Ablauf kann beispielsweise einen ausgewählten Inhalt lesen, mit KI verarbeiten, dich um Prüfung bitten und das Ergebnis als Notiz oder Datei speichern.

Im Code-Projekt entwickelst du eine App im Gespräch mit OpenCode. Plane zunächst schreibgeschützt oder baue eine private Prüffassung. Vorschau, tatsächliche Dateiänderungen und Prüfstatus stehen nebeneinander; du übernimmst Änderungen ausdrücklich und stellst die App anschließend privat bereit. Ausgewählte Lumen-Materialien helfen beim Bauen. Die fertige App kann über die Host-Oberfläche gewählte Quellen verwenden sowie geprüfte Notizen und Projektaufgaben mit Erinnerung anlegen. Die erste Vorschau unterstützt eigenständige HTML-Apps mit eingebettetem CSS und JavaScript.

Manuelle Starts, Zeitpläne und unterstützte Datei-/Projektereignisse verwenden dieselben Quellen- und Aktionsrechte. Testläufe, einzelne Schritte, Pausieren, Fortsetzen, Bestätigen und Abbrechen machen den Ablauf nachvollziehbar. Eine geänderte Automation wird nicht still wieder aktiviert; automatische Starts benötigen einen erfolgreichen Test des aktuellen Plans.

Kleine generierte Apps laufen abgeschirmt. Sie bekommen nicht automatisch Netzwerkzugriff, Zugangsdaten oder Zugriff auf andere Apps. Code & Automation ist keine Freigabe für beliebige Shellbefehle auf deinem Server. [Code-Sammlung](docs/code-automation.md) · [Aktuelle Bausteinabläufe](docs/code-automation-v3.md).

### Lumen Routinen und Aufträge – auch bei geschlossenem Browser

Routinen führen eingerichtete Aufgaben zu einem Zeitpunkt, in Intervallen oder bei unterstützten Änderungen aus. Die eine Ruhezeit und Zeitzonen sind berücksichtigt; unveränderte Berichte sollen dich nicht immer wieder benachrichtigen.

Aufträge laufen auf dem Server weiter und zeigen Status, Fehler sowie dauerhafte Ergebnisse. Du kannst laufende Arbeit abbrechen. Automatische Läufe sind begrenzt, unter anderem auf 24 Starts je Konto und Tag; Rechte und nötige Freigaben gelten auch im Hintergrund. Die Desktopverbindung und externe Dienste müssen erreichbar sein, wenn ein konkreter Schritt sie braucht.

### Lumen Audio – aufnehmen, verstehen und anhören

Lade eine Aufnahme hoch oder starte bewusst eine Browseraufnahme. Lumen kann Sprache lokal auf dem Server transkribieren und daraus mit dem eingerichteten KI-Modell eine Zusammenfassung oder ein Hörskript erstellen. Diktat und ein ausdrücklich gestarteter Sprachdialog sind ebenfalls vorhanden.

Spracherkennung und optionale Vertonung benötigen die passenden Modelle und genügend Arbeitsspeicher. Die vorhandene lokale Erkennung ist pro Verarbeitung auf 15 Minuten beziehungsweise 32 MB begrenzt. Mikrofon und Wiedergabe werden nicht heimlich aktiviert. [Aufnahme und Transkription](docs/media-contract.md) · [Lokale Stimmen](docs/voice-contract.md).

### Lumen Haushalt – Verträge, Geräte und Fristen

Halte Verträge, Geräte und eigene Ereignisse fest. Ergänze Anbieter, Referenz, Beginn, Frist, Notizen und ausgewählte Belege. Dokumente bleiben mit ihren Dateiversionen und bestehenden Zugriffsrechten verbunden.

Fristerinnerungen werden bewusst eingerichtet. Sie berücksichtigen Vorlauf und die Ruhezeit, kündigen aber keine Verträge und lösen keine Zahlung oder Nachricht aus. [Haushalt](docs/household-contract.md).

### Lumen Vault – Geheimnisse geschützt aufbewahren

Verwalte Passwörter, Tokens und vertrauliche Einträge in einem persönlichen Tresor. Im Browser werden Tresordaten lokal entschlüsselt; der Server speichert verschlüsselte Fassungen. Gemeinsame Tresore besitzen eigene Mitglieder und Rollen. Auf geeigneten Geräten erleichtert ein Passkey die Entsperrung; die Masterpassphrase bleibt für die Wiederherstellung wichtig.

Lumen kann veröffentlichte Beschreibungen von Einträgen finden, damit es einen passenden Zugang vorschlagen kann. Mit **Für Lumen nicht freigeben** verbirgst du einen Eintrag auch aus diesem Katalog. Das eigentliche Secret darf erst nach deiner Bestätigung für die konkret gezeigte Aktion verwendet werden und wird nicht als Klartext an das Sprachmodell gegeben. Bei einem verschlossenen Tresor musst du ihn zuerst entsperren. Eine ausdrücklich bestätigte Dienstsitzung kann für die angezeigte Laufzeit weitergelten.

Geräte-Passkeys benötigen passende Browser-/Betriebssystemunterstützung; andernfalls bleibt die Masterpassphrase. Der Browser, seine Erweiterungen und der Serverbetreiber gehören zur Vertrauensgrenze. [Tresor, Freigaben und Grenzen](docs/vault-web.md) · [Dienstfreigaben aus dem Tresor](docs/vault-mcp-sessions.md).

### Lumen Sicherungen – getrennt vom Tresor

Sicherungen haben einen eigenen Menüeintrag. Dort siehst du die gemeldeten verschlüsselten Gerätesicherungen, Stände, Markierungen, Prüfzeiten und Speicherverbrauch. Eine Wiederherstellungsanfrage führt zur Auswahl des Zielgeräts und der nötigen zeitlich begrenzten Freigabe.

Die eigentlichen Daten werden mit Restic auf dem Desktop verschlüsselt. Nur du besitzt den unabhängigen Sicherungsschlüssel. Ohne ihn kann auch der Server nicht wiederherstellen. Dateiauswahl und Entschlüsselung erfolgen auf dem Zielgerät in Lumen Vault. Die Aufräumvorschau löscht keine Stände und aktiviert keinen automatischen Löschplan.

Eine Gerätesicherung ersetzt keine Sicherung des Servers selbst. Ein sichtbarer Erfolgsstatus ersetzt außerdem keine überprüfte Wiederherstellung. [Gerätesicherungen](docs/backups.md) · [Server sichern und wiederherstellen](docs/server-recovery.md).

### Lumen Mitteilungen – sehen, was dich braucht

Die Mitteilungszentrale sammelt Hinweise zu Aufgaben, Erinnerungen und Ergebnissen. Du kannst sie lesen, schließen, später erinnern lassen oder das zugehörige Objekt öffnen. Der Zustand eigener Servermeldungen kann auf verbundenen Geräten abgeglichen werden.

Das Öffnen einer Mitteilung genehmigt keine darin vorgeschlagene Aktion. Fremde Desktopbenachrichtigungen werden nicht automatisch auf den Server kopiert oder an die KI gesendet. Mobile Zustellung benötigt die jeweiligen Geräte- und Mitteilungsfreigaben. [Mitteilungen](docs/notifications.md).

### Lumen Geräte und System – Verbindungen unter deiner Kontrolle

Sieh verbundene Desktops und Mobilgeräte, verwalte deren Zugriffsrechte und widerrufe Verbindungen. Für Desktops gibt es freigegebene Statusabfragen, Diagnose- und ausgewählte Verwaltungsaktionen. Wake-on-LAN benötigt einen dafür eingerichteten Sender im selben lokalen Netz.

Der Start von Lumen System wird am Desktop bestätigt. Statusabfragen richten sich nach den dort eingerichteten Rechten; es gibt keine allgemeine Bildschirmüberwachung oder beliebige Fernsteuerung. Vor dem Trennen zeigt Lumen, welche Funktionen wegfallen. Getrennte Geräte bleiben als verwaist erkennbar; Kontoinhalte und Sicherungen werden nicht ungefragt gelöscht. [Diagnose](docs/device-diagnostics.md) · [Geräteverwaltung](docs/device-management.md) · [Trennen und Datenentscheidung](docs/device-disconnection.md).

### Lumen Einstellungen – KI, Speicher und Freigaben

Richte deinen KI-Anbieter ein, teste eine Modellverbindung und wähle die passende Nutzung. Zugangsschlüssel werden verschlüsselt gespeichert. Der anonyme OpenCode-Startzugang ist derzeit deaktiviert. OpenCode mit eigenem Schlüssel sowie andere eingerichtete Anbieter und freigegebene eigene Anbieteradressen bleiben nutzbar; deren Kosten richten sich nach dem gewählten Zugang.

Die Speicherverwaltung verbindet freigegebene Datenträger, NAS-Ziele oder S3-kompatiblen Speicher mit den jeweiligen Datenklassen. Der Assistent hilft beim Einordnen und Prüfen; ein KI-Vorschlag ersetzt keine erfolgreiche Verbindungsprüfung. Externe Ziele werden vom Betreiber zuerst bereitgestellt. Ein fehlendes optionales Ziel wird nicht still durch einen neuen lokalen Datenbestand ersetzt. [Speicher einrichten](docs/storage.md).

## Deine Daten und die Grenzen

- **Konten und Freigaben:** Jede Person meldet sich mit ihrem eigenen Konto an. Einladungen, Projektrechte und Gerätefreigaben begrenzen den Zugriff. Für Konten stehen Passphrasen, optionale Zwei-Faktor-Anmeldung und Wiederherstellungscodes bereit; ein Tresor-Passkey ist davon getrennt.
- **KI-Anbieter:** Inhalte, die du für eine KI-Aufgabe verwendest, können an den eingerichteten Anbieter übertragen werden. Selbstbetrieb bedeutet nicht automatisch, dass jede KI-Verarbeitung lokal stattfindet.
- **Verschlüsselung:** HTTPS schützt die Verbindung. Tresore und Gerätesicherungen haben zusätzliche eigene Verschlüsselung. Normale Notizen, Gespräche und Projekte sind nicht dadurch insgesamt Ende-zu-Ende-verschlüsselt.
- **Geräte:** Ein verbundenes Gerät erhält nur die erteilten Bereiche und Aktionen. Synchronisation kann widerrufen werden; bereits heruntergeladene Daten oder abgeschlossene externe Aktionen lassen sich dadurch nicht zurückholen.
- **Betrieb:** Der Betreiber ist für Updates, Zertifikate, Speicher und überprüfte Serversicherungen verantwortlich. Modellantworten können fehlerhaft sein; wichtige Ergebnisse und Aktionen bleiben prüfbedürftig.

Die genaue technische Abgrenzung steht in [SECURITY.md](SECURITY.md), dem [Konto- und Projektmodell](docs/account-resources.md) und den [Sync-Verträgen](docs/sync-security.md).

## Betrieb, Quellcode und weiterführende Informationen

### Installation mit dem privaten Containerpaket verwalten

Für eine Installation mit dem oben beschriebenen privaten Containerpaket verwenden die Befehle denselben privaten Datenordner wie bei der Installation:

```sh
~/.local/share/lumen-server/lumen status
~/.local/share/lumen-server/lumen logs
~/.local/share/lumen-server/lumen stop
~/.local/share/lumen-server/lumen start
```

Starten und Stoppen löscht keine Daten. Den Datenordner nicht einfach verschieben, kopieren oder einer anderen Installation zuweisen; dafür ist eine geprüfte Wiederherstellung nötig. Der getrennte Rust-Updater prüft signierte Releases, sichert Daten und Schlüssel und installiert aus Lumen heraus. Der voreingestellte Updatekanal gehört zum privaten Paketangebot, das noch nicht öffentlich ist; einen eigenen Kanal stellt der Betreiber ein. Automatische Installation ist standardmäßig ausgeschaltet. [Server-Updates einrichten](docs/server-updates.md) · [Containerbetrieb](deploy/container/README.md).

### Quellcodeinstallation verwalten

```sh
./lumen status
./lumen stop
./lumen start
./lumen logs
```

Bei einem eigenen Datenpfad jeweils `--directory /dein/pfad` ergänzen. Schlüssel
und Daten werden bei Start/Stop beibehalten. Ein erneutes `install --build` baut
den gewählten Quellstand; vor einem Update Daten und Schlüssel sichern. Die
bisherigen Einstiege `./install-source.sh` und `./install.sh --from-source` führen
zum selben Installer. Es gibt keine zweite Vorbereitung über `deploy/install.py`.

<details>
<summary>Technische Hinweise zur Desktopanbindung</summary>

Aktuelle Lumen-Desktopinstallationen enthalten den nativen Verbindungsdialog. Für ältere Installationen kann `python3 desktop/install.py` den `lumen-server://`-Handler und den zunächst inaktiven Benutzerdienst ergänzen. Der Dienst baut ausgehende HTTPS-Verbindungen auf; er öffnet keinen eingehenden Port.

Der ältere Connector bleibt für automatisierte Abläufe verfügbar:

```sh
python3 desktop/lumen_connect.py mcp-config
python3 desktop/lumen_connect.py backup-init
python3 desktop/lumen_connect.py backup ~/Documents
python3 desktop/lumen_connect.py snapshots
python3 desktop/lumen_connect.py check
python3 desktop/lumen_connect.py restore latest ~/Lumen-Wiederherstellung
```

Die erzeugte `opencode-mcp.json` enthält einen privaten Bearer-Zugang und gehört weder ins Git noch in Chat-Prompts. Der MCP-Endpunkt ist `https://DEIN-SERVER/mcp/`; allgemeine OAuth-Registrierung für fremde Clients wird damit nicht angeboten. Restic muss lokal installiert sein. Bewahre `backup.key` getrennt auf. Für eine Wiederherstellung brauchst du außerdem Repository-Adresse, Sicherungszugang und ein vertrautes TLS-Zertifikat; das Ziel muss leer sein. Laufende Lumen-Datenbanken über die vorhandenen konsistenten Desktop-Exporte sichern, nicht durch unkoordinierte Dateikopien.

</details>

Die Weboberfläche verwendet React/TypeScript, die API einen nativen Rust-Dienst, die Datenhaltung PostgreSQL und die Auftragsverarbeitung einen separaten Worker. OpenCode führt die freigegebenen Modellaufträge aus; Caddy stellt HTTPS bereit. Die Engine ist kontogebunden und mit Landlock/seccomp begrenzt. [Engine-Abschirmung](docs/engine-isolation.md).

- [Dokumentation: Installation, Alltag, Betrieb und technische Verträge](docs/README.md)
- [Funktionsumfang und Grenzen](CAPABILITIES.md)
- [Sicherheitsgrenzen und Meldeweg für Sicherheitslücken](SECURITY.md)
- [Weitere App-Details](docs/apps.md)
- [Lizenz: AGPL-3.0-only](LICENSE), [Geltungsbereich](LICENSE-PLAN.md) und [Hinweise zu Drittkomponenten](THIRD_PARTY_NOTICES.md)

Zugangsdaten, persönliche Inhalte, `.env`, Container-Volumes und lokale Laufzeitdaten gehören nicht in dieses Repository.

### Drive-Dokumentwerkzeuge

Drive bietet Lumen-Einstiege für einzelne und mehrere Dokumente: besprechen,
zusammenfassen, analysieren, erklären, übersetzen und beschreiben. Die Auswahl öffnet einen
Gesprächsentwurf; Inhalte liest das Modell über die vorhandenen paginierten Werkzeuge.
Originale bleiben über ihre Server-ID und aktuellen Rechte gebunden.

Die Inhaltssuche bereitet Drive-Dateien schrittweise mit dem lokalen Leser vor; Photos
behalten ihre eigene Verarbeitung. Unter „Inhaltssuche & Vorbereitung“ sind Fortschritt,
Wiederholen und Abschalten erreichbar. Ableitungen liegen im PostgreSQL-Datenvolume,
mit 2 MiB pro Datei und 128 MiB pro Nutzer als logischem JSON-Budget; PostgreSQL- und
Suchindex-Overhead kommen hinzu. Ausschalten entfernt eigene Ableitungen, keine Originale.
Nicht vorbereitete Quellen bleiben direkt über den Leser nutzbar.

Office-Inhalte und OCR lassen sich abschnittsweise im Reader öffnen. Die PDF-Werkstatt
schreibt aus expliziten Seitenrezepten eine neue persönliche Drive-PDF: zusammenfügen,
auswählen, ordnen, drehen, lokale OCR und dauerhaft schwärzen. Schwärzungen bauen sämtliche
Ausgabeseiten aus bereinigten Pixeln neu auf. Das separate, bereits für Compose eingerichtete
`LUMEN_COMPOSE_SCRATCH`-Volume ist erforderlich; es gibt keinen Systemdisk-Fallback.
Keine neuen Abhängigkeiten oder externen Konverter. Alte binäre DOC/XLS/PPT bleiben
als nicht unterstützt ausgewiesen.
