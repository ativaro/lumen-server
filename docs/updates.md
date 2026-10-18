# Geprüftes Update mit getrennten Datenständen

`deploy/update.py` läuft direkt am Linux-Docker-Host (kein entfernter Docker-Kontext). Bei der Proxy-Zuweisung werden vorhandene Docker-Netze und lokale LAN-/VPN-Routen ausgeschlossen. Die Webanwendung erhält keinen Docker-Socket.
Der Betreiber gibt ein Release-Archiv und dessen **separat vertrauenswürdig bezogene**
SHA-256 an. Ein Hash aus derselben ungesicherten Downloadquelle beweist keine Herkunft.
Private HTTPS-Downloads unterstützen `LUMEN_DOWNLOAD_TOKEN` als Umgebungsvariable;
bei einem Wechsel des Downloadhosts wird dieser Header entfernt. Alternativ das
Archiv über den bestehenden privaten Git-Zugang lokal bereitstellen.

```sh
python3 deploy/update.py --archive /private/lumen-release.tar --sha256 RELEASE_SHA256 --destination /srv/lumen-next --repository /mnt/second-disk/lumen-recovery --password-file /private/recovery-password
```

Das verschlüsselte Recovery-Repository muss vorher eingerichtet sein. Genügend
freier Speicher für einen vollständigen zweiten Serverstand ist erforderlich.
Laufende Aufträge erst abschließen oder ausdrücklich anhalten. Die Zwischenkopie wird vor dem Pausieren gegen den geschätzten Umfang und eine Reserve von mindestens 1 GiB beziehungsweise 5 % des Dateisystems geprüft. Während der Ausgabe wird dieselbe Reserve weiter geprüft; bei Platzmangel bleiben die ursprünglichen Daten erhalten und die Dienste werden wieder gestartet. Mit `--scratch-dir /mnt/backup/recovery-scratch` (vorhandenes Verzeichnis) oder `LUMEN_RECOVERY_SCRATCH` liegt die Zwischenkopie auf einem anderen Datenträger; ohne Angabe bleibt sie in `.runtime`. Der Host-Assistent bietet dasselbe optionale Feld. Das Werkzeug:

1. prüft Archivhash, Größe und Pfade vor Änderungen am laufenden System;
2. hält Schreibdienste an und erstellt eine konsistente verschlüsselte Sicherung;
3. stellt diesen Stand in **neue** Volumes und ein neues Installationsverzeichnis; wählt dafür vorab ein freies privates Proxy-Subnetz und setzt Proxy-/API-Adressen sowie den vertrauenswürdigen Proxy gemeinsam. Die getrennte Proxy-Verbindung und exklusive API-Adresse bleiben erhalten; die Konfiguration wird auch nach dem Wechsel auf neue Images beibehalten;
4. baut die neue Quelle, migriert nur die Kopie und prüft API, DB, Worker-Import und Webkonfiguration;
5. schreibt den dauerhaften Umschaltpunkt, bevor Web/Worker neue Arbeit annehmen.

Fehler **vor** dem Umschaltpunkt starten die ursprünglichen Container mit deren
unveränderten Volumes. Nach dem Umschaltpunkt würde ein Rückfall neue Schreibdaten
verlieren: dann wird ausschließlich die neue Installation fortgesetzt. Bei
Prozessabbruch oder Stromausfall aus dem ursprünglichen Verzeichnis ausführen:

```sh
python3 deploy/update.py --recover
```

Der Zustand steht ohne Zugangsdaten in `.runtime/update.json`. Erfolgreiche Updates
nennen das künftig aktive Verzeichnis. Weitere Updates dort starten. Alte Volumes
und verschlüsselte Snapshots bleiben erhalten; keine automatische Bereinigung.
Die alte Installation nicht parallel wieder starten. Ein grafischer Host-Assistent und signierte Kanaldateien sind vorhanden.
Der tatsächliche private Veröffentlichungsort und Vertrauensschlüssel fehlen noch;
ohne Server-Remote wird kein vermeintlich öffentlicher Einzeiler erfunden.

## Grafischer Host-Assistent und signierte Kanaldateien · 06.10.2026

Der zuvor offene grafische Ablauf ist jetzt in `deploy/operator_console.py`
vorhanden, einschließlich englischer Oberfläche und optionalem Desktopstarter.
`deploy/releases.py` erstellt und prüft signierte private Kanaldateien. Eine echte
Hosting-Adresse samt produktivem Vertrauensschlüssel bleibt einzurichten.
[Bedienung und Sicherheitsgrenzen](host-console.md).
