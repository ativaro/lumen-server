# Lumen Geräteverbindung trennen

Implementierung vom 11.10.2026; noch kein Rollout auf den persönlichen Desktop,
lokales Docker oder Talos Staging/Produktion. Persönliche Geräte wurden nicht getrennt.

## Bedienung

Unter Geräte → Verbindung ersetzt eine Folgenübersicht die bisherige einfache
Bestätigung. Sie nennt die erteilten Freigaben, die dieser Desktop verliert:
Synchronisation, Sicherungen, Servergespräche/Ergebnisse, Benachrichtigungen,
Geräteverwaltung und weitere Dienste, soweit freigegeben.

„Trennen und Daten behalten“ widerruft Geräte- und Backupzugriff. Das Gerät bleibt
unter „Getrennt / verwaist“ sichtbar, auch nach Neuladen und auch bei früher als
entfernt markierten Geräten. Bloße Nichterreichbarkeit macht ein Gerät nicht verwaist.
Serveraufträge und serverseitige Automationen werden nicht pauschal abgebrochen.

Der native Verbindungsdialog bietet denselben Einstieg. Er holt die Vorschau vom
Server und archiviert die bisherigen Verbindungseinstellungen erst nach dessen
Bestätigung. Keine bestätigte Antwort bedeutet keinen behaupteten Erfolg.
Nach verlorener Antwort ist die Wiederholung sicher; ein inzwischen anderes
Verbindungsprofil wird nicht getrennt. Alte Server ohne diesen Endpunkt müssen
zuerst aktualisiert werden. Offline gibt es keinen stillen lokalen Trenn-Fallback.

## Datenentscheidung

- **Behalten:** bestehende Gerätesicherungen bleiben, der Zugriff des alten
  Geräts bleibt beendet. Die Entscheidung ist gespeichert.
- **Auf anderem Gerät wiederherstellen:** vorhandene, auf eine Stunde begrenzte
  lesende Recovery-Freigabe. Der Sicherungsschlüssel bleibt beim Nutzer.
- **Endgültig löschen:** extra Auswahl mit exaktem Gerätenamen. Nur Backups
  dieses Geräts werden betroffen. Aktive Recovery-Freigaben müssen vorher enden.
  Der bestehende Collector löscht die zugeordneten Objekte; solange Speicher
  nicht erreichbar oder die Queue nicht abgearbeitet ist, bleibt „Löschung
  ausstehend“ sichtbar. Neue Backups oder Recovery-Freigaben sind gesperrt.

Lokale Originaldateien, der lokale Tresor sowie Notizen, Gedächtnis, Projekte,
Drive-Dateien und Tresore im Konto/Arbeitsraum bleiben erhalten. Ein Gerät ist
nicht ihr alleiniger Eigentümer. Inhaltliche Löschungen erfolgen in den jeweiligen
Fachansichten, nicht pauschal über eine Geräteverbindung.

Providergrenze: alte REST-Ziele laufen append-only. Hier wird ein verbindlicher
Löschauftrag gespeichert und „Betreiberbereinigung erforderlich“ angezeigt.
Es erfolgt keine Erfolgsmeldung für eine nicht ausgeführte physische Löschung.
Bei S3 und Dateispeicher nutzt die Bereinigung vorhandene Adapter; Betreiber-
Snapshots, S3-Versionshistorien und unabhängige Serversicherungen werden nicht
mitgelöscht. „Gelöscht“ bezeichnet den aktiven Lumen-Gerätebackupbestand.

## Vertrag und Prüfung

Migration `096_device_lifecycle.sql` ergänzt Trennzeitpunkt und Datenentscheidung.
Für historische Trennungen ohne Nachweis wird kein Zeitpunkt erfunden.
`GET /api/devices/{id}/disconnection` liefert die Vorschau nur an den Eigentümer.
`POST /api/devices/{id}/backup-disposition` nimmt `retain` oder `delete` entgegen;
Löschen verlangt `confirm_name`. `DELETE /api/devices/{id}` bewahrt den Eintrag;
der alte Parameter `remove=true` versteckt ihn nicht mehr.
`GET /bridge/disconnect` prüft die aktuellen Geräterechte; `POST /bridge/disconnect`
beendet nur die eigene Verbindung. Ein widerrufener Token kann ausschließlich
diese Bestätigung wiederholen, keine Daten lesen oder die Aufbewahrung ändern.

Prüfungen mit isoliertem PostgreSQL, temporären Dateizielen und separatem SeaweedFS
im Produktions-Image: Eigentümergrenzen, endgültiger Tokenwiderruf, sichere
Wiederholung, Bestandsprüfung, Recovery-Sperren, verspätete Schreibversuche,
Collector-Ausfall/Wiederanlauf, unveränderte andere Sicherungen und Kontodaten.
Zusätzlich echte Restic-Sicherung/Prüfung/Wiederherstellung über HTTP.

Native Qt-Prüfung: Vorschau, Abbrechen, verlorene Antwort, Wiederholung und
geschützte Archivierung mit synthetischen Daten. Browser: bestehende Geräte-
Regression sowie neuer Ablauf auf Deutsch/Englisch bei 360/768/1440 Pixeln,
Abbrechen, Fehler und Wiederholung, Erhalt nach Neuladen, Namensbestätigung,
offene Löschung und REST-Betreiberzustand. Web-Build und gezielte Ruff-Prüfung
bestanden; bestehende große Web-Bundles und ältere kompakte Python-Formatierung
sind nicht Teil dieser Änderung.

## Auslieferung

API und Worker benötigen dieselbe Migration/Implementierung; Web danach oder
gemeinsam aktualisieren. Erst anschließend den nativen Connector ausliefern.
Die Quellen des Connectors sind in `desktop/` und im passenden Desktop-Checkout
`lumen-search-qml/files/` gespiegelt. Der Connector wurde nach erfolgreichem
Serverrollout lokal installiert; beide Vorgängerdateien waren identisch mit der
geprüften Ausgangsfassung und wurden gesichert.
Im Checkout vorhandene parallele Branding-/Settings-/Dashboard-Änderungen gehören
nicht automatisch zu diesem Release. Vor Rollout einen isolierten Kandidaten
aus dem freigegebenen Serverstand und diesem Feature erzeugen, auf Staging prüfen
und die bestehende Sicherung vor produktiver Migration ausführen.

Am 11.10.2026 auf Staging, Produktion und lokal ausgerollt. Der persönliche
Wechsel von Example Org sowie die geprüfte Wiederherstellung eines behaltenen Backups
nach Widerruf sind in `../tasks/example-org-production-switch.md` dokumentiert.
