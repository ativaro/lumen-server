# Lumen Code: Entwicklung und Ausführung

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

Befehle laufen ohne weitere Einrichtung auf **Lumens Rechner**, direkt im Projektordner:
`lumen_computer_run` im Code-Gespräch, Terminal, Git, App-Start, Vorschau und parallele
Zweige. Es ist die Sandbox von Lumens Rechner (unten), schreibbar nur die Arbeitskopie
`working/` und der Ordner `home/` daneben (HOME, TMPDIR, mit pip oder npm Installiertes);
Netz nur HTTPS, DNS und die Ports des Projekts (zusätzliche Verbindungsports wirken hier
nicht). Ein Befehl gehört dem Projekt und läuft, bis er endet, jemand ihn beendet, die
Person den Auftrag abbricht oder der Dienst neu startet. Wählt ein Projekt unter
**Build & Test** ein SSH-Ziel, laufen die Befehle dort, ebenfalls über `lumen_computer_run`; eine eigene Shell
hat die Engine nicht. Der Projektordner gehört zum privaten Kontext. Sobald der Lauf
Fremdes gelesen hat, startet jeder weitere Befehl auf Lumens Rechner ohne Netz.
Auf einem SSH-Ziel werden dann auch Aufrufe der dort freigegebenen MCP-Programme abgelehnt.
Gespeicherte Einstellungen bleiben: „kein Ziel“ heißt Lumens Rechner. Keine Datenmigration.

Statische HTML-/JavaScript-Apps werden über den vorhandenen isolierten Desktop-
Vorschaubereich direkt als Dateien gelesen, ohne Startbefehl oder Buildziel. Eine
CSP-Sandbox sperrt Serverzugriffe, Formulare und fremde Netzverbindungen. Apps mit
eigenem Server hören auf `$PORT`; läuft er auf einem SSH-Ziel, führt ein privater SSH-Tunnel dorthin.
Die Browser-Vorschau wird auf einer getrennten HTTPS-Adresse geöffnet (Einrichtung unten).

Prozessausgaben der Projektbefehle liegen unter jobs/build bzw. jobs/plan, getrennt von
Projektdateien und Gesprächsprofilen. LUMEN_CODE_LOG_BYTES (Standard 16 MiB) und
LUMEN_CODE_LOG_RETENTION_DAYS (Standard sieben Tage) begrenzen aufbewahrte Ausgaben.
Archivieren/Widerruf beendet die zugehörigen Prozesse. Ein Dienstneustart startet
keine alten Befehle neu. Der Betreiber dimensioniert den festen Code-Dienst passend
für seine gleichzeitig geöffneten Engines; keine dynamischen Projektcontainer.

## Lumens eigener Rechner

Der Code-Dienst stellt neben den Projekten auf `127.0.0.1:8034` (Laufzeitschlüssel) jedem
Auftrag eine Shell bereit (`rust/src/own_computer.rs`). Im Code-Gespräch ist ihr Ordner der
Projektordner (oben); sonst:
`LUMEN_CODE_ROOT/.computer/<Person>/<Gespräch>/` mit `box/` (Arbeitsordner, HOME, TMPDIR;
dort bleiben Dateien und mit pip oder npm Installiertes) und `jobs/` (Ausgaben und
Rückgabecodes, für Befehle unerreichbar). Daneben hat jede Person `.computer/<Person>/keep/`,
ihren bleibenden Ordner. Im HOME jedes Befehls, auch im Code-Gespräch, zeigt der Verweis
`~/.lumen-keep` dorthin: Alle ihre Gespräche, Routinen und Wecken sehen und beschreiben ihn,
Skripte und dort Installiertes (`python3 -m venv ~/.lumen-keep/venv`,
`npm install --prefix ~/.lumen-keep`) sind beim nächsten Mal noch da, und die Werkzeugbeschreibung
sagt dem Modell, dort zuerst nachzusehen. Befehle anderer Personen bekommen ihn nicht, auf einem
SSH-Ziel und am Rechner der Person gibt es ihn nicht. Der Verweis ist bewusst keine Variable: Eine
dort fehlende Variable würde aus `"$X"/*` ein `/*` machen, ein fehlender Verweis nur einen Pfad, den
es nicht gibt. Er ist versteckt, damit `~/*` ihn nicht nennt; wird er entfernt, bleibt der Inhalt,
und der nächste Befehl legt ihn wieder an. Programme, die bei der Installation ihren Pfad festhalten
(etwa die Skripte eines venv), merken sich den Weg über den Verweis dieses Gesprächs. Gleichzeitige
Läufe teilen den Ordner ohne Sperre, wie zwei Shells im selben Ordner.

**Teilaufträge** benutzen dieselben Befehle und damit den Browser, im Ordner des Gesprächs ihres
Hauptlaufs: Dateien sind ohne Kopie auf beiden Seiten da, der Teil nennt in seiner Antwort die Pfade.
Der Port gehört dagegen zum eigenen Gespräch, sonst bedienten zwei Teile mit
`--remote-debugging-port=$PORT` denselben Browser: `$PORT` ist je Teil ein anderer, `$RUN_PORT` der des
Hauptlaufs. Was ein Teil an einem eigenen Port anbietet, erreichen die anderen nicht. Die Netzregel gilt
für die ganze Familie, und ein Teil wird nie beobachtet. Bricht die Person den Hauptauftrag ab, enden auch
die Befehle aller seiner Teile; endet der Hauptauftrag anders, die der Teile, die er offen zurücklässt.

Befehle laufen in `bash` (mit der eigenen `~/.profile`) in derselben
Landlock-/seccomp-Sandbox wie die Code-Engine: schreibbar nur `box/` und `keep/` (lesbar zusätzlich `/etc/passwd`, `group`, `debian_version`, `services`, `protocols`, `mime.types`, `/etc/fonts`, `/dev/zero`), Netz nur HTTPS, DNS
und die eben genannten Ports. Grenzwerte (`prlimit`) kann ein Befehl nur für sich selbst lesen
und ändern. Abweichend darf der Rechner Dateirechte, Eigentümer,
Zeitstempel und erweiterte Attribute ändern (git, pip, tar); diese Aufrufe vermittelt
Landlock nicht, sie treffen jede Datei, deren Pfad ein Befehl kennt, ohne sie lesen oder
beschreiben zu können. Damit ein Befehl so niemanden aussperrt, gibt sich der Dienst vor jeder
Benutzung und beim Start die eigenen Rechte an seinen Ordnern zurück (Code-Wurzel,
`.controller.lock`, `.computer`, `.ssh-targets` samt den Dateien der Buildrechner, die Ordner von
Person und Gespräch, den Projektordner samt seinen Einträgen) und entfernt dort eine Vorgabe-ACL. Ein Befehl, der das dauernd wiederholt, stört alle, bis sein Auftrag
abgebrochen, er mit `lumen_computer_stop` beendet oder der Dienst neu gestartet wird; andere
Personen können ihn nicht beenden. Läufe ohne Zuschauer, die Privates und Fremdes gelesen haben,
starten Befehle ohne Netz. Ein Befehl läuft, bis er endet, die Person den Auftrag abbricht,
`lumen_computer_stop` ihn beendet oder der Dienst neu startet; ein Neustart startet nichts
erneut. Jeder Befehl läuft unter einem eigenen Prozess, der alles behält, was er startet: Beenden
trifft auch abgelöste Programme (neue Sitzung, leere Umgebung), auch im Code-Gespräch und wenn der
Befehl den Weg zum Projekt verschlossen hält. Stoppen und Herunterfahren antworten in fester Zeit;
läuft dann noch etwas, meldet `lumen_computer_stop` nicht „beendet“, sondern nennt es, und das
Beenden geht weiter. Der Befehl gilt als fertig, sobald seine Shell endet, und was sie im
Hintergrund lässt, läuft weiter; im Code-Gespräch bleibt der Endwert dagegen leer, bis nichts mehr
läuft. Beide Ordner liegen auf dem Datenträger der Lumen-Daten, ohne eigene Größengrenze, und
bleiben bestehen, wenn ein Gespräch gelöscht oder ein Konto deaktiviert wird (gelöscht wird ein
Konto nicht). Eine Vollsicherung des Datenträgers enthält sie, eine reine Datenbanksicherung nicht.
Die Speichergrenze des Dienstes ist in den Compose-Dateien 2 GB.

Zur Herkunft gilt wie bei Drive: Eine Datei im bleibenden Ordner trägt keine; was ein Befehl
ausgibt, zählt immer als fremd. Ein dort abgelegtes Skript kann aus einem Lauf stammen, der Fremdes
gelesen hatte, und der erste Befehl eines späteren Laufs ohne Zuschauer führt es noch mit Netz aus.
Beim Privaten ist der Ordner weiter als Drive: Was ein Befehl dort liest, zählt nicht als Privates,
auch wenn ein früherer Lauf Privates dort abgelegt hat; aus Drive gelesen zählte es.

### Browser

Das Rechner-Abbild trägt Debians `chromium-headless-shell` (ohne Fenster). `chromium` ist dort
`lumen-backend` unter anderem Namen (`own_computer::browser`) und startet ihn mit `--no-sandbox
--no-zygote --in-process-gpu --disable-dev-shm-usage`: ein gewöhnliches Programm in Lumens Rechner,
kein Werkzeug und keine Lauf-Art, mit denselben Ordner- und Netzgrenzen wie jeder Befehl. Nur dieser
Rechner darf dafür zusätzlich verbundene SEQPACKET-Socketpaare (`packet_pairs` in `isolate`); die
Code-Engine und die anderen Helfer nicht, dort startet der Browser nicht.

`--dump-dom`, `--screenshot` und `--print-to-pdf` erledigen eine Seite in einem Befehl. Zum Klicken und
Tippen läuft er mit `--remote-debugging-port=$PORT` im Hintergrund und wird über DevTools bedient (Node
hat `WebSocket` eingebaut); wer Playwright will, installiert `playwright-core` in den Ordner und nennt
`/usr/local/bin/chromium` als `executablePath`. Mitgeliefert ist es nicht.

Das Ende eines Auftrags lässt Hintergrundprogramme laufen. Deshalb endet jeder so gestartete Browser
nach einer Stunde von selbst (`LUMEN_BROWSER_SECONDS` im Befehl setzt eine andere Zeit);
`lumen_computer_stop`, ein Abbruch durch die Person und ein Neustart beenden ihn früher.

Grenzen:

- Die eigene Absicherung des Browsers ist aus: Eine Lücke in ihm gäbe einer fremden Seite die Rechte
  dieses Rechners (Ordner des Gesprächs und bleibender Ordner samt Cookies darin, HTTPS und DNS
  überallhin).
- Er erreicht wie `curl` auch Web-Oberflächen im Heimnetz oder Cluster auf Port 443, dort mit Klicken,
  Tippen und Seiten-JavaScript.
- Auf Kerneln unter Landlock ABI 10 ist UDP nicht beschränkt; Seiten könnten dort WebRTC oder QUIC nutzen.
- Alle Gespräche teilen sich den Speicher des Dienstes; ein Browser mit einer Seite braucht etwa
  180 MB, mit einer schweren Seite über 600 MB.
- Wie viele Befehle zugleich laufen, begrenzt nichts außer diesem Speicher: Die Plätze des Workers zählen
  Läufe, nicht ihre Programme.

### Ein Browser, den sie selbst bedient

`lumen_computer_hand_over {url, reason}` ist für den Schritt, den nur die Person tun kann: eine Anmeldung, eine
Prüffrage, ein zweiter Faktor. Der Lauf wartet mit einer Karte. Dort öffnet sie einen Browser in Lumen (in ihrem
Webbrowser, auch am Handy; nicht in einem gekoppelten Programm), sieht ein Bild der Seite und tippt, schreibt und rollt
selbst darin. Nach „Fertig“ geht der Lauf weiter, ruft das Werkzeug erneut auf und bekommt den Port dieses Browsers:
`$BROWSER_PORT` in Befehlen, die ab dann starten, nie in denen eines Teilauftrags, um ihn wie oben über DevTools zu
bedienen. Bevor sie nach demselben Browser erneut gefragt wird, nimmt der Dienst den Port zurück und beendet die
Befehle, die ihn hatten; Browser, Seite und Anmeldung bleiben, und der Port kommt mit ihrem nächsten „Fertig“ wieder.
Lässt sich so ein Befehl nicht sicher beenden, endet stattdessen der Browser. Was er herunterlädt, liegt sofort in `Downloads/` des Gesprächsordners, auch während sie
ihn noch bedient; der Lauf kann es dort vor „Fertig“ lesen. Eine Datei steht erst unter ihrem Namen, wenn sie vollständig
ist; ist der Name schon vergeben, bekommt sie eine Nummer (`rechnung (2).pdf`), nichts wird ersetzt.

- Nur in ihrem eigenen Gespräch, dem sie zuschaut: nicht in Teilaufträgen, Routinen, Weckern, geteilten Gesprächen oder
  Code-Projekten. Nur `https`.
- Der Dienst von Lumens Rechner startet den Browser selbst hinter der Grenze von `isolate`, ohne Shell und `~/.profile`
  von ihr, mit einem eigenen Wegwerf-HOME. Solange eine Karte auf sie wartet, kann sich kein Befehl mit ihm verbinden.
  Was sie tippt, wird nirgends aufgehoben: kein Beleg, Protokoll oder Fehlertext enthält es.
- Er endet mit seinem Lauf, mit „Nicht jetzt“, mit einem Abbruch, einem Neustart des Dienstes und nach einer Stunde
  (`LUMEN_BROWSER_SECONDS` des Dienstes), und mit ihm die Anmeldung. Eine Nachfrage fragt sie erneut.
- Ein Browser je Auftrag. Wird im selben Lauf nach einer anderen Adresse gefragt, öffnet sich darin eine neue Seite.
  Ein Skript, das ein früherer Befehl in eine Seite selbst gelegt hat, bleibt bei dieser Seite.
- Nach „Fertig“ kann Lumen dort, was sie kann. Dass nur gesendet, gekauft, geändert oder gelöscht wird, was der Auftrag
  verlangt, ist eine Anweisung ans Modell, keine Sperre.
- `url` kann aus einer Mail oder einem Suchtreffer stammen; eine Phishing-Mail kann so eine gefälschte Anmeldeseite
  dorthin bringen, und kein Passwort-Manager warnt durch Nicht-Ausfüllen. Karte und Ansicht nennen den Rechnernamen.
- Eine Seite, die den Browser ohne Fenster abweist, lässt sich so nicht benutzen; nichts verkleidet ihn. Hat sie einen
  verbundenen Rechner mit einem Browser-Programm, kann der Lauf dort arbeiten.
- Auswahllisten werden in der Seite gezeichnet, ein Tipp wählt also einen Eintrag. Eine Liste in einem Rahmen einer
  anderen Seite oder in einem eigenen Baustein der Seite (Shadow-Root) bleibt die des Browsers: Dort wählt ein Tipp
  nicht; die ersten Buchstaben tippen und „Enter“, oder die Pfeiltasten einer Tastatur.
- Der Speicher eines solchen Browsers zählt zu dem des Dienstes (`LUMEN_CODE_MEMORY`): etwa 200 MiB mit einer
  einfachen Seite, mit einer schweren mehr (Grenzen oben); echte Anmeldeseiten sind nicht gemessen.

### Bilder ansehen

`lumen_files_read` mit `path` statt `id` zeigt dem Modell ein PNG- oder JPG-Bild von Lumens Rechner:
aus dem Ordner des Gesprächs, im Code-Gespräch aus dem Projektordner, oder aus `~/.lumen-keep/…`. Es ist
dieselbe Bildansicht wie bei einer Drive-Datei (höchstens 512 MiB, für das Modell auf höchstens 1600
Pixel verkleinert), mit den Rechten des Rechners: nicht in Gesprächen, die andere lesen, und beim
Planen im Projekt gar nicht. PDF-Seiten und der eigene Rechner der Person gehören nicht dazu, und
`lumen_files_describe` (für Modelle ohne Bildeingabe) nimmt keinen Pfad. Das Bild zählt wie die
Ausgabe eines Befehls als Fremdes, nicht als Privates: Ansehen allein nimmt einem Lauf ohne Zuschauer
das Netz nicht. Hat er außerdem Privates der Person gelesen, arbeitet er wie immer ohne Netz.

### Dateien wandern

`lumen_files_transfer` (`rust/src/file_transfer.rs`) bringt eine Kopie einer Datei Byte für Byte von
Drive, aus einem Mail-Anhang oder von einem Rechner nach Drive oder auf einen Rechner, höchstens
256 MiB in einem Aufruf, und ersetzt nie eine vorhandene Datei. Beide Rechner beantworten dafür
dieselben zwei Anfragen in Stücken von höchstens 512 KiB (`rust/src/computer_files.rs`):

- `take` mit `job`, `path`, `offset`: Antwort `name`, `size`, `data` (Base64).
- `put` mit `job`, `path`, `name`, `offset`, `data`, `size`, `sha256`: Antwort `written`, beim letzten
  Stück nach geprüfter Summe `done` und `path`. Die Stücke sammeln sich in `.lumen-<job>.part` neben dem
  Ziel. Nennt `path` einen Ordner, behält die Datei `name`. Liegt dort schon genau diese Datei, ist die
  Antwort `done`; eine andere bleibt unberührt.

Lumens Rechner nimmt nur Pfade im Ordner des Gesprächs und im bleibenden Ordner (`~/.lumen-keep/…`) und
folgt keinem Link. Am Rechner der Person
braucht es eine Lumen-Desktop-Fassung, die `take` und `put` kennt; eine ältere lehnt ab, ohne etwas
auszuführen. Was vom eigenen Rechner der Person nach Drive wandert, zählt dort als ihres (wie die
Ausgaben ihres Rechners), was aus einem Mail-Anhang oder von Lumens Rechner kommt, nicht. Nach Drive
schreibt das Werkzeug in einem Gespräch, dem die Person zuschaut, und in ihren eigenen Routinen und Wecken
ohne Rückfrage ([Neues in Drive](../docs/acts.md#new-items-in-drive)).

`lumen_drive_update` (dieselbe Datei) speichert eine Datei von Lumens Rechner als neue Fassung der Drive-Datei,
die der Lauf gelesen hat: gleicher Name und Ordner, die Fassung davor bleibt. Es nimmt Id und Stand
(`revision`) der Datei, den Pfad auf Lumens Rechner, deren SHA-256-Summe und einen Satz dazu, was anders ist.
Es ist eine Änderung (`effect: changes`) und wartet wie jede Änderung; eine inzwischen geänderte Datei oder
andere Bytes als die genannte Summe werden abgelehnt, bevor die Person gefragt wird, und noch einmal bei ihrem
Erlauben. Eine Datei vom eigenen Rechner kommt zuerst mit `lumen_files_transfer` herüber.

### Am Rechner der Person

Mit `computer` (Kennung eines Desktops aus `lumen_devices_list`) erreichen dieselben drei Werkzeuge
die Sitzung der Person an diesem Rechner, ohne Sandbox. Der Code-Dienst ist nicht beteiligt: Die API
legt den Befehl in den vorhandenen Dauerabruf des gekoppelten Desktops (`rust/src/mcp_desktop.rs`,
`/bridge/programs/poll` und `/reply`; nur im Speicher des einen API-Prozesses, nie wiederholt). Der
Desktop nimmt ihn nur an, solange dort „Lumen darf diesen Rechner benutzen“ an ist, und führt jeden
Befehl in einer eigenen systemd-Benutzereinheit aus (Lumen Desktop, `native/service/README.md`).
Fehlt die Antwort, ist der Ausgang unklar, nie ein Erfolg. Bricht die Person den Auftrag ab, nennt
der Server dem Desktop die Befehle, die er beenden soll; ist der Rechner dann nicht erreichbar, wirkt
es beim nächsten Abruf. `lumen_devices_list` sagt je eigenem Desktop, ob er gerade da ist
(`reachable`) und benutzt werden darf (`lumen_may_use`). War er nicht da oder läuft ein Befehl
länger als der Lauf, wartet ein Wecken darauf (`lumen_wake` mit `computer.back` oder `command.done`,
[Code & Automation](../docs/code-automation.md#wake-ups-set-by-lumen-2026-12-01)).

**Wer:** das eigene Gespräch, dem die Person zuschaut (von einem anderen Gerät mit dem Recht „Geräte
steuern“), und ihre eigenen Routinen und Wecken. Nicht: Teilaufträge, geteilte Gespräche, Mitglieder,
Code-Automationen, und kein Lauf ohne Zuschauer in einem Gespräch, in dem ein Programm
in ihrem Namen einen Zug begonnen hat (es kann Lumen dort ein Wecken setzen lassen). Was am Desktop
gefragt wurde, während dessen Bestätigung abgelaufen war, sperrt ebenso, aber nur bis die Person das
Gerät wieder bestätigt ([Bestätigung](../docs/acts.md)).

**Ohne Zuschauer nach Fremdem** fragt der erste `lumen_computer_run` oder `lumen_files_transfer` dort die
Person (`tool_approval`):
Der Aufruf wird nicht ausgeführt, der Lauf wartet bis zu 7 Tage, nach ihrer Erlaubnis ruft das Modell erneut
auf. Die Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Laufs, die nächste Ausführung fragt wieder; nach
Ablehnen oder Ablauf startet in diesem Lauf nichts und wird nicht erneut gefragt. Nachsehen und
Beenden fragen nie. „Fremd“ ist hier enger als beim Abfluss
(`outflow::foreign_here`, Zielbild-Entscheidung 58: Mail, Web, Dienstantwort, von anderen Geteiltes);
Web und Änderungen in Lumen behalten `outflow::foreign`. Je Werkzeug steht es im Vertrag:

- `reads_foreign` zählt, außer eine Regel nimmt den einzelnen Aufruf aus.
- `own_if: "computer"`: die Ausgabe des eigenen Rechners (`computer` gesetzt) zählt nicht; die von
  Lumens Server-Rechner zählt.
- `own_if: "store"`: Beim Lesen prüft der Server, ob alles Gezeigte sicher ihres ist, und vermerkt es
  am Beleg (`own:read`): eigene Ablage ohne weitere Mitglieder, von ihr geschrieben; nichts aus der
  Inbox Übernommenes (Notiz, Projektaufgabe, Verknüpfung, gespeicherter Anhang: am Übergabebeleg
  oder am Link zurück in die Inbox erkannt); keine kopierten oder übertragenen Dateien; andere Läufe nur, wenn sie
  selbst nichts Fremdes gelesen haben; den Auftragstext einer Routine nur, wenn sie ihr allein gehört, sie sie laufen
  hatte (eingeschaltet oder mit einem Lauf) und er nicht von einem Wecken stammt, das nach fremdem Inhalt gesetzt wurde. Ohne Vermerk ist der Aufruf fremd, auch bei Werkzeugen ohne
  `reads_foreign`, die Texte anderer zeigen können (Projekt, Gedächtnis, Haushalt, die Antwort des Hauses).

Ohne Werkzeug zählen fremde oder ungeklärte Inhalte eines Infrastruktur-Auftrags, Anhänge, eine übergebene Mail oder Mitteilung, der
Text eines externen Ereignisses (auch nach der Ruhezeit), eine übernommene Wiederholung, Antworten
entfernter Dienste; mitgegebene Notizen und Gedächtnis-Einträge, sobald eine davon nicht ihre ist. Belege
von vor dieser Fassung tragen keinen Vermerk und zählen als fremd.

Nicht erkennbar und darum als ihres gezählt: Text aus Web oder Mail, den sie selbst abgetippt oder
eingefügt hat, und was Lumen selbst geschrieben hat (`lumen_notes_create`,
Gedächtnis, Projektaufgabe), auch wenn der schreibende Lauf Mail oder Web gelesen hatte; die Namen
verknüpfter Gespräche eines Projekts; und Dateien auf ihrem Rechner.

## Code-Dienst aus Quellen bauen

Im Repository-Stamm auf einem Linux-x64-Rechner:

```sh
docker build -f deploy/Dockerfile.code-runtime -t lumen-code-runtime:local .
```

Der Build verwendet öffentliche, per Digest gepinnte Node-/Python-Images und
denselben geprüften OpenCode-Build wie das API-Image (die veröffentlichten Images beider kommen ohne ihn; der
laufende Server lädt ihn von seinen Herstellern herunter). Die Plugin-Abhängigkeiten
werden aus der vorhandenen Sperrdatei installiert. Eine interne Lumen-Registry,
ein vorgebautes API-Image und Registry-Zugangsdaten sind dafür nicht erforderlich.
Die Linux-Isolation wird erst beim Start der Engine benötigt; ein erfolgreicher
Image-Build allein bestätigt sie noch nicht.

## Externe Builds und Tests über SSH

Ein Code-Projekt kann unter **Build & Test** ein freigegebenes SSH-Ziel auswählen.
Die Befehle des Modells (`lumen_computer_run`) und die Prozessansicht verwenden dasselbe Ziel.
Die Einrichtungsansicht prüft ein bereits freigegebenes Ziel über echtes SSH: System,
Shell, Eigentümer/Rechte des Buildordners, freien Speicher und vorhandene Werkzeuge.
Die Prüfung schreibt keine Projektdateien und ändert das gewählte Ziel erst nach
„Dieses Ziel für das Projekt verwenden“. Ein erfolgreicher Test ist eine Momentaufnahme;
der aktuelle Zugriff und der Hostschlüssel werden bei jeder weiteren Verbindung erneut geprüft.
Die eingeschränkte OpenCode-Engine bleibt auf Lumen Server. Planung liest die lokale Projektkopie;
Remote-Shellbefehle sind im Planmodus gesperrt. Ein nicht erreichbares oder
widerrufenes Ziel erzeugt einen Fehler; Lumen wechselt nicht von selbst den Rechner.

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
unter Einstellungen → Verwaltung → Buildrechner einrichten (siehe unten).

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

**Fertige Seiten brauchen keine Einrichtung.** Ohne Vorschau-Adresse öffnen sich `index.html`
und ihre relativen Dateien in Lumen, in einem Rahmen, den der Server selbst abschottet:
keine Anmelde-Cookies, kein Browserspeicher und keine Seiten, Dateien oder Anfragen von außen.
WebRTC lässt sich im Browser nicht sperren. Öffne deshalb nur Apps, denen du vertraust.
Verwende relative Pfade (`assets/…`, nicht `/assets/…`).

**Eine App mit eigenem Server** braucht eine Vorschau-Adresse. Die Serververwaltung setzt
`LUMEN_CODE_PREVIEW_ORIGIN=https://preview.example.invalid` auf API/Worker. Für
`*.preview.example.invalid` sind DNS, ein gültiges TLS-Zertifikat und ein ausschließlich zum
nativen Lumen-Backend (`lumen-proxy-api:8090`) leitender Reverse Proxy erforderlich; er
reicht den `Host` und WebSocket-Upgrades unverändert durch. Mit Docker Compose kommt die
Zeile in die `.env` der Installation (danach `lumen start`): Der Webserver der Installation
übernimmt diese Namen dann selbst, mit Lumens eigenem Zertifikat; ein öffentliches
Platzhalter-Zertifikat braucht eine DNS-Prüfung in einem eigenen Reverse Proxy.

Diese Adresse darf nicht die Anmeldeadresse sein. **Nimm eine eigene Domain**: Eine App auf
einem Namen unterhalb der Anmeldeadresse (`preview.lumen.example` zu `lumen.example`) kann
Cookies für die Anmeldeadresse setzen. Das meldet Personen ab oder lässt sie nach dem
Abmelden als jemand anderes angemeldet erscheinen. Deshalb richtet das
Installationsprogramm keine Vorschau-Adresse selbst ein.

Jedes geöffnete Vorschaufenster bekommt einen zufälligen eigenen Hostnamen. Deshalb
teilen zwei Projekte weder Origin noch Cookies. Ein einmaliger Startlink gilt 60
Sekunden; die anschließende HttpOnly-/Secure-Host-Cookie-Freigabe höchstens 15 Minuten.
Jede Anfrage prüft zusätzlich die ursprüngliche Lumen-Sitzung, das Konto und die
aktuellen Projekt-/Geräterechte. Abmelden, Archivieren oder Rechteentzug beendet den
Zugriff. Lumen-Cookies, Runtime-Zugang und SSH-Schlüssel werden nicht zur App geleitet.

**Statische Dateien** öffnet `index.html` und relative Assets aus der Prüffassung.
**Laufender App-Server** leitet HTTP und WebSockets zum Hauptport (`$PORT`) weiter, auf
Lumens Rechner direkt, bei einem SSH-Ziel über denselben privaten Tunnel. Startbefehl zuvor im Code-Chat
oder Terminal ausführen. Damit funktionieren auch Live-Aktualisierungen etwa mit Vite.
Der Reverse Proxy muss WebSocket-Upgrades unverändert zur API weiterleiten.
WebSockets benötigen die eigene Vorschau-Origin und dieselbe Cookie-Freigabe;
sie prüfen Rechte bei jeder Nachricht und im Leerlauf jede Sekunde. Text, Binärdaten
und ausgehandelte Unterprotokolle bleiben erhalten. Pro API-Prozess sind höchstens
32 Verbindungen und Nachrichten bis 1 MiB zulässig; Warteschlangen sind begrenzt.
Externe CDN-Ressourcen bleiben durch die Vorschau-CSP gesperrt.
Ohne diese Betreiber-Einrichtung nennt die Oberfläche für Apps mit eigenem Server die
fehlende Voraussetzung; eine solche App läuft nie auf der Lumen-Anmeldeadresse.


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

Unter **Einstellungen → Verwaltung → Buildrechner** kann eine vollständige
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
