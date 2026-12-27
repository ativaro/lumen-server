# Gesamten Server sichern und wiederherstellen

Die verschlüsselten Desktop-Sicherungen sind ein Teil der Serverdaten. Für einen
Totalverlust werden zusätzlich PostgreSQL, Ergebnisdateien, Anwendungsschlüssel,
Gerätezugänge, den separaten `service-keys`-Bestand und die TLS-Identität benötigt. Das von Lumen nach
`code-runtime/engine/` heruntergeladene Programm OpenCode fehlt im Paket: Nach dem Wiederherstellen lädt Lumen es erneut herunter.
Für Quellcode-/Compose-Installationen erstellt `deploy/recovery.py` ein
konsistentes Paket und sichert es mit Restic. Der Restic-Schlüssel muss unabhängig
vom Server aufbewahrt werden; die Anwendungsschlüssel stehen ausschließlich im
verschlüsselten Paket beziehungsweise in `.env` und dem privaten Schlüsselvolume
des laufenden Servers. Eine `.env`-Kopie allein enthält nicht alle Dienstschlüssel.

Dieser Recoveryweg setzt den passenden Quellcheckout, dessen Compose-Projekt
und Git-Revision sowie Python 3 und Restic auf dem Host voraus. Er ist kein
Werkzeug innerhalb des sourcefreien Containerpakets. Bei einer Installation über
den Ein-Befehl-Weg nicht einfach im Paketordner ausführen: dort liegen weder
Git-Quellen noch die erwarteten Compose-Volumes. Deren privater Instanzordner,
PostgreSQL-Export, Dienstschlüssel und externe Ziele brauchen einen dafür
geprüften Betreiber-Restoreweg. [Containerbetrieb](../deploy/container/README.md).


## Das eigene Sicherungsgerät mit den Einstellungen verbinden

Unter **Einstellungen → Verwaltung → Serversicherung** sehen Serveradministratoren den
letzten gemeldeten Erfolg der Vollsicherung und den nächsten Termin. Eine separat
eingerichtete Datenbanksicherung hat ihre eigene Zeile. **Jetzt sichern** fordert nach
Bestätigung dieselbe Vollsicherung an, die auf dem Gerät auch nach Zeitplan läuft.
Ein fehlender Bericht bedeutet, dass Lumen das Ergebnis noch nicht kennt.

1. Auf dem eigenen Linux-Sicherungsgerät die vorhandene verschlüsselte
   Vollsicherung als systemd-Benutzerdienst verwenden (Typ `oneshot`, ohne
   `RemainAfterExit`). Sie muss bei Fehler mit einem Fehlercode enden und auf
   das eigene Gerät sichern. Der zugehörige Kalender-Timer hat denselben
   Grundnamen. Ziel, Zugang, Zeitplan und Umfang werden an diesem Dienst
   eingerichtet. Vor der Verbindung dort einen Stand prüfen und eine getrennte
   Kopie des Restic-Passworts verwahren. Der Update-Rückweg auf der Serverplatte
   und die Sicherung eines einzelnen Desktops sind keine Vollsicherung auf
   dem eigenen Gerät.
2. Einen eigenen Austauschordner auf dem Sicherungsgerät anlegen, zum Beispiel
   `/srv/lumen-sicherungsstand`, darin den Unterordner `requests`. Beide liegen
   auf demselben Dateisystem. Dem Sicherungsdienst Schreibrecht auf beide geben.
   Der Server-API nur Leserecht auf den Austauschordner und Schreibrecht auf
   `requests` geben. Bei einem Netzlaufwerk die tatsächlichen Dienst-UIDs und
   die Rechte auf dem Gerät berücksichtigen. Nur dieses Ordnerpaar bereitstellen.
   Repository, Schlüssel und Benutzerbus bleiben auf dem Sicherungsgerät.
3. Auf diesem Gerät die zum Serverstand gehörende Linux-Datei `lumen-backend`
   (im API-Image unter `/usr/local/bin/lumen-backend`, passend zu Architektur
   und Systembibliotheken des Geräts) mit dem Konto des Sicherungsdienstes
   dauerhaft starten, zum Beispiel als
   systemd-Benutzerdienst mit `Restart=on-failure`. Der erste Name nach dem
   Ordner erscheint in der Seite. Danach kommen die Grundnamen der vorhandenen
   Dienste ohne `.service`. Der letzte Dienst ist optional.

   ```sh
   lumen-backend backup-device /srv/lumen-sicherungsstand "Mein Sicherungsgerät" server-vollsicherung server-datenbanksicherung
   ```

4. Den freigegebenen Ordner im API-Container z. B. unter
   `/run/lumen-server-backup` lesbar und dessen Unterordner `requests`
   dort schreibbar einbinden. In der API `LUMEN_SERVER_BACKUP_CONTROL` auf
   `/run/lumen-server-backup` setzen. Für Compose eignen sich Bind-Mounts in
   der eigenen Override-Datei, für Kubernetes ein vom Gerät bereitgestelltes
   Volume mit diesen beiden Mounts. Jeder Server braucht seinen eigenen
   Austauschordner und die zugehörigen Sicherungsdienste.
5. In den Einstellungen den Gerätenamen und den letzten Erfolg mit dem Dienst
   auf dem Gerät vergleichen. Den Zeitplan dort am vorhandenen Timer ändern.
   Bei einer fehlgeschlagenen Sicherung steht die Ursache im Journal dieses
   Dienstes. War das Gerät ausgeschaltet, führt es eine liegengebliebene
   manuelle Anforderung nach mehr als 90 Sekunden nicht mehr aus.

### Bei Verlust des Servers

Die Kopie auf dem Sicherungsgerät und der getrennt aufbewahrte Notfallschlüssel
sind auch dann nutzbar, wenn die Weboberfläche ausgefallen ist. Für
Quellcode-Compose gilt der unten gezeigte Restore-Befehl. Bei einem
Containerpaket oder Cluster ist der zum Sicherungsformat gehörende Rückweg des
Betreibers erforderlich. Dafür einen leeren Ersatzserver und neue Volumes
bereitstellen. Eine Cluster-Rücksicherungsprobe, die ihren Test-Namespace
anschließend entfernt, stellt keinen Ersatzserver für den Betrieb her. Erst
nach Prüfung der Inhalte und Abschalten der alten Instanz die Adresse umlegen.

## Quellcode-Compose

Auf dem Docker-Host der passenden Quellinstallation mit installiertem Restic:

```sh
python3 deploy/recovery.py --repository /mnt/second-disk/lumen-recovery --password-file /private/recovery-password backup --init
```

`--init` nur beim ersten Anlegen. Anschließend denselben Befehl ohne `--init`
verwenden. Restic unterstützt auch ein zweites Netzwerk-/Objektziel. Zugangsdaten
gehören in die dafür vorgesehenen Restic-Umgebungsvariablen, nicht in URLs.
Das Passwortfile benötigt Modus 0600. Es wird weder mitgesichert noch ausgegeben.

Die Sicherung wartet nicht auf unklar laufende Aufträge, sondern verlangt deren
Abschluss oder bewusstes Anhalten. Während der lokalen Momentaufnahme sind Web,
Worker, Code-Rechner, API und Backup-Eingang kurz gestoppt. Danach starten sie
wieder, während das konsistente Paket verschlüsselt hochgeladen wird. Temporäre Klartextdateien
liegen nur im privaten Arbeitsverzeichnis und werden auch bei Fehlern entfernt.

Auf einem frischen Docker-Host mit einer Kopie dieses Wiederherstellungswerkzeugs:

```sh
python3 recovery.py --repository /mnt/second-disk/lumen-recovery --password-file /private/recovery-password restore --destination /srv/lumen-restored --project lumen-restored
```

Der Zielordner muss leer oder neu sein. Das Werkzeug prüft vor dem Zurückholen, dass der Docker-Host weder Container (auch gestoppte) noch Volumes enthält. Ein neuer Projektname allein reicht nicht. Bestehende Daten
werden nie überschrieben oder gelöscht. Hashprüfung findet vor der Übernahme
statt. Die im Paket enthaltene Quellfassung wird gebaut; die Datenbank wird in
leere Volumes zurückgespielt. Die Anwendung bleibt zunächst gestoppt. Prüfe die
wiederhergestellte `.env` und schalte die alte Instanz ab, bevor das Ersatzsystem
unter derselben Adresse startet:

```sh
cd /srv/lumen-restored
docker compose up -d --wait
```

Bei gleicher Adresse und wiederhergestellter TLS-Identität behalten gekoppelte
Geräte ihren Zugang. Bei anderer Adresse ist bewusstes Umverbinden nötig.
Administratoren haben mit dem Wiederherstellungsschlüssel Zugriff auf den ganzen
Serverzustand. Persönliche KDBX-/Restic-Inhalte bleiben zusätzlich mit ihren
separaten Tresor-/Backup-Schlüsseln verschlüsselt.

Dieses Werkzeug wird am Docker-Host ausgeführt. Der Webdienst erhält dafür keinen
Docker-Socket. Der vorhandene [Host-Betriebsassistent](host-console.md) ist ein eigener
Betreiberweg mit seinen Voraussetzungen; die Web-App erhält dadurch keinen
Docker-Socket. Die hier gezeigten Befehle sind keine automatische Wiederherstellung
jedes beliebigen Container-/Kubernetes-Aufbaus.


Storage update 061: new vault ciphertext goes to the storage assigned to vaults (since update 478 the
normal storage unless another target was chosen); old database ciphertext remains readable until verified migration. Opt-in encrypted file objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and all external targets; external targets are
not copied by the existing server recovery bundle. Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
