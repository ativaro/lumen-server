# Lumen Server · Host-Assistent für Quellcodeinstallationen

Diese Anleitung gilt für den Host-Assistenten im Git-Checkout mit dessen eigener
Compose-Installation. Für eine neue Instanz den [privaten Containerinstaller](private-install.md)
verwenden. Das quellfreie Containerpaket enthält diesen Python-Assistenten nicht;
seine Datenablage ist kein automatisch unterstütztes Restore-/Update-Ziel dieser
Werkzeuge. Die normale Web-App besitzt einen eigenen Bereich für Gerätebackups.


Der grafische Host-Assistent bündelt **Sichern**, **Wiederherstellen**, **Update**
und **unterbrochenes Update fortsetzen**. Er verwendet unverändert die geprüften
Werkzeuge `deploy/recovery.py` und `deploy/update.py`. Die normale Server-Web-App
bekommt keinen Docker-Socket und keine Betreiberrechte.

Auf einem lokalen Desktop einmal `python3 deploy/operator_console.py --install-shortcut`
ausführen. Danach **Lumen Server · Betrieb** im Anwendungsmenü öffnen. Alternativ
`python3 deploy/operator_console.py`. Deutsch und Englisch sind auswählbar.

Der Assistent bindet ausschließlich `127.0.0.1:18749`. Ein zufälliger Schlüssel im
URL-Fragment autorisiert genau diese laufende Instanz; Host, Origin und Header
werden geprüft. Die Startadresse ist ein Betreiberzugang und darf nicht geteilt
werden. Sie liegt nur in `.runtime/operator.url` (0600), nicht in Serverdaten oder
Git. Erneutes Starten öffnet das vorhandene Fenster. Keine externe Portfreigabe.
Auf einem VPS kann der Betreiber diesen Loopback-Port durch seinen eigenen
SSH-Tunnel erreichen; Lumen-Anmeldedaten alleine ersetzen keinen Hostzugang.

## Bedienung

1. Vorgang wählen. Der Assistent zeigt dessen Auswirkungen.
2. Recovery-Repository und Passwort eingeben; ein neues Repository nur beim ersten
   Sichern initialisieren. Das Passwort separat verwahren.
3. Für Restore/Update ein **getrenntes leeres** Installationsverzeichnis angeben.
   Restore benötigt zusätzlich einen neuen Compose-Projektnamen.
4. Beim Update Archiv plus vertrauenswürdige SHA-256 angeben oder einen signierten
   privaten Kanal prüfen. Die Prüfung füllt Archiv und Hash aus; sie startet kein Update.
5. Angaben und Wartungsfenster bestätigen. Fortschritt bleibt beim Schließen des
   Browsers erhalten, solange der Hostprozess läuft. Nur ein Vorgang gleichzeitig.

Passwörter liegen nur während der Ausführung in einer privaten temporären Datei;
Unterprogramme bekommen deren Pfad. Der Downloadtoken für den signierten Kanal bleibt in der laufenden
Host-Anwendung; beim eigentlichen Quellarchiv-Update erhält der Unterprozess ihn
als `LUMEN_DOWNLOAD_TOKEN`. Dieser Weg ist vom temporären Forgejo-Lesetoken des
neuen Containerinstallers getrennt. Keine Geheimnisse in Argumenten, HTTP-Logs oder
Statusausgaben. Fehler werden allgemein angezeigt; anschließend Rechte, Speicher,
aktive Aufträge und [Betriebsleitfaden](../deploy/README.md) prüfen. Nach einem
Prozess-/Stromausfall beim Update ausdrücklich den Wiederanlauf wählen.

## Privater signierter Kanal

`python3 deploy/releases.py pack --output /private/release --signing-key /private/signing.pem`
erzeugt ein Git-Archiv ohne `.env`, Laufzeitdaten oder unversionierte Dateien und
`channel.json`. Voraussetzung: sauberer Arbeitsstand und ein privater Ed25519-
Schlüssel (0600). Der Schlüssel wird **nicht** automatisch erstellt oder verteilt.
Das Manifest enthält Revision, Archivname und SHA-256 mit Ed25519-Signatur.

Archiv und Manifest liegen nebeneinander auf einem privaten HTTPS-Endpunkt.
Der **separat bezogene** öffentliche Schlüssel wird auf dem Docker-Host hinterlegt.
Kanalabrufe erlauben keine Weiterleitungen. Ein optionales Bearer-Token schützt den
Download; TLS-Prüfung bleibt aktiv. Signaturprüfung verwendet OpenSSL; die bestehende
Update-Routine prüft zusätzlich den Archivhash und sichere Archivpfade.

Der private [Container-Download auf Forgejo](private-install.md) ist verfügbar.
Er verwendet feste Installer-/Paketprüfsummen und Image-Digests, nicht dieses
Ed25519-Kanalformat. Für den hier beschriebenen **signierten Quellcode-Updatekanal**
ist in diesem Repository kein verbindlicher Hosting-Endpunkt mit produktivem
Vertrauensschlüssel vorgegeben. Ein beliebiger Kanal darf daher nicht als
eingerichtet gelten. Eine Signatur belegt die Herkunft vom Schlüsselinhaber,
keine Lizenz-, Funktions- oder Produktionsabnahme.

Für Sicherung und Update kann im Host-Assistenten ein vorhandenes absolutes Zwischenspeicherverzeichnis auf einem anderen Datenträger gewählt werden. Ohne Angabe gilt `LUMEN_RECOVERY_SCRATCH` oder `.runtime`. Kapazität und Reserve werden vor dem Pausieren geprüft; während der Ausgabe wird vor dem Unterschreiten der Reserve abgebrochen.
