# Gesamten Server sichern und wiederherstellen

Die verschlüsselten Desktop-Sicherungen sind ein Teil der Serverdaten. Für einen
Totalverlust werden zusätzlich PostgreSQL, Ergebnisdateien, Anwendungsschlüssel,
Gerätezugänge, den separaten `service-keys`-Bestand und die TLS-Identität benötigt.
Für Quellcode-/Compose-Installationen erstellt `deploy/recovery.py` ein
konsistentes Paket und sichert es mit Restic. Der Restic-Schlüssel muss unabhängig
vom Server aufbewahrt werden; die Anwendungsschlüssel stehen ausschließlich im
verschlüsselten Paket beziehungsweise in `.env` und dem privaten Schlüsselvolume
des laufenden Servers. Eine `.env`-Kopie allein enthält nicht alle Dienstschlüssel.

Dieser Recoveryweg setzt den passenden Quellcheckout, dessen Compose-Projekt
und Git-Revision sowie Python 3 und Restic auf dem Host voraus. Er ist kein
Werkzeug innerhalb des sourcefreien Containerpakets. Bei einer Installation über
die private Einzeile nicht einfach im Paketordner ausführen: dort liegen weder
Git-Quellen noch die erwarteten Compose-Volumes. Deren privater Instanzordner,
PostgreSQL-Export, Dienstschlüssel und externe Ziele brauchen einen dafür
geprüften Betreiber-Restoreweg. [Containerbetrieb](../deploy/container/README.md).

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

Die Zielinstallation und alle Compose-Volumes müssen neu sein. Bestehende Daten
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


Storage update 061: new vault ciphertext requires explicitly configured additional
storage; old database ciphertext remains readable until verified migration. Opt-in encrypted file objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and all external targets; external targets are
not copied by the existing server recovery bundle. Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
