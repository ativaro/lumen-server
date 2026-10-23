# Gesperrter Fotoordner · 08.10.2026

Nutzerentscheidung: Passkey und Wiederherstellungsschlüssel, kein PIN-Zugang. Die Funktion gehört zu Lumen Fotos und ist immer persönlich, auch wenn andere Fotobibliotheken oder einzelne Originale freigegeben sind.

## Bedienung und Grenzen

Einrichten: zufälligen Wiederherstellungsschlüssel außerhalb von Lumen sichern, letzte acht Zeichen bestätigen, kompatiblen PRF-Passkey anlegen. Danach JPEG/PNG/WebP vom Gerät hinzufügen, ansehen, entschlüsselt herunterladen, in den eigenen geschützten Papierkorb verschieben und wiederherstellen. Ein Ersatz-Passkey kann mit dem Wiederherstellungsschlüssel eingerichtet werden. Der gesperrte Ordner sperrt beim Verlassen der Ansicht, bei verborgenem Browser-Tab und nach fünf Minuten ohne Eingabe.

Dateien vom Gerät werden im Browser verschlüsselt hochgeladen; davon unabhängige
Klartextkopien bleiben erhalten. Zusätzlich ist das bewusste **Verschieben** aus
Photos vorhanden: erst verschlüsseln und zurücklesen, dann das autorisierte
Original sowie seine Vorschauen/Metadaten aus dem sichtbaren Bestand nehmen.
Mehrversionige Dateien und noch laufende Fotoaufträge werden dafür abgewiesen.
Alben, Favoriten, Bildnotizen und Analysen dieses Originals werden entfernt;
separate Kopien, Notizen und Backups nicht. Dies ist keine Garantie physischer
Löschung aller alten Datenträgerblöcke.

**Zurück in Photos** entschlüsselt in eine neue normale Datei; anschließend
landet die geschützte Fassung im geschützten Papierkorb. Maßgeblich sind die
Rechte des tatsächlichen Zielordners, nicht eine pauschale Projektmitgliedschaft.
Kein vorhandener Pictus-Tresor wurde automatisch migriert. Videos, Dateien über
64 MiB und endgültiges Leeren des geschützten Papierkorbs bleiben außerhalb
dieses Vertrags. Papierkorbdateien belegen weiterhin Speicher.

Passkeys benötigen einen Hostnamen über HTTPS oder localhost und PRF-Unterstützung. Ein HTTPS-Zertifikat für eine IP-Adresse macht diese noch nicht zu einer gültigen WebAuthn-RP-ID. Recovery bleibt auf sicheren Ursprüngen verfügbar. Bei Wechsel des Ursprungs ist zunächst Recovery nötig. Verlorene Passkeys und verlorener Recovery-Schlüssel sind zusammen nicht serverseitig zurücksetzbar.

## Daten und Sicherung

Ein zufälliger 256-Bit-Masterschlüssel wird clientseitig separat durch Passkey-PRF und zufälligen 256-Bit-Recovery-Schlüssel umhüllt. Foto-Passkeys haben einen eigenen User-Handle `photo:<vault UUID>`; der bestehende Lumen-Vault-Handle bleibt unverändert.

`LMPHOT01` enthält einen 24-Byte-Größenheader, verschlüsselte JSON-Metadaten, eine verschlüsselte JPEG-Vorschau und Originalteile bis 1 MiB. Pro frischer Asset-UUID entsteht über HKDF ein eigener AES-256-GCM-Schlüssel. IV 0, 1 und 2+ trennen Metadaten, Vorschau und Originalteile. AAD bindet Formatversion, Tresor, Asset, Teilnummer und Originalgröße. Bestehende Asset-IDs lassen sich nicht überschreiben. Envelopeformat, Anzahl, Größen und Uploadzeit sind serverseitig sichtbar, Dateiname, Bildinhalt und GPS nicht.

Die Schlüsselhüllen liegen in `photo_locks`. Ciphertext liegt über den vorhandenen Dateispeicher und die Quota der persönlichen internen Speicherzuordnung in `files` mit `purpose=photo_locked`; `photo_locked_assets` verwaltet Auswahl und Papierkorb. Der Server dekodiert diese Inhalte nicht. Vorschauen werden nur clientseitig entschlüsselt. Schlüssel sind während der Sitzung nicht exportierbare CryptoKeys; beim Sperren werden Referenzen entfernt, Requests abgebrochen und Blob-URLs widerrufen. Wie bei jeder Webanwendung setzt das vertrauenswürdigen ausgelieferten Clientcode und ein nicht kompromittiertes Browsergerät voraus.

Sicherung umfasst PostgreSQL einschließlich neuer Tabellen, die vorhandenen Speicherobjekte und den **separat** aufbewahrten Recovery-Schlüssel. Eine reine Quellcodesicherung reicht nicht. Ein vollständiger unabhängiger Wiederherstellungs-/Migrationslauf bleibt Teil des offenen E-Umfangs.

Upload verwendet den bestehenden globalen Slot und 180-Sekunden-Timeout; die Rohdaten werden beim Lesen begrenzt. Ein dauerhaftes GC-Journal vor dem Objektschreiben wird während Veröffentlichung gesperrt. Dateizeilen und Entfernen des GC-Markers committen atomar. Fehlschlag/Absturz lässt einen bereinigbaren Ciphertext-Upload zurück, keinen Klartext und keine unquotierte dauerhafte Veröffentlichung.

## Historische Nachweise vom 08.10.2026

- 29 Backendtests für Fotos, Sammlungen, gesperrte Dateien, Drive-Organisation/Sync, Speicherschutz und Vault-Sync bestanden. Nach Zusammenführung des Gedächtnis-Stands `f4a52f9`: 31 Tests einschließlich Gedächtnis-Abgleich bestanden; Web-Build sowie Drive-/Auftragsrückweg und Sammlungs-Browserpfad nochmals grün.
- `npm run test:photos`: echter mehrteiliger verschlüsselter Roundtrip, Recovery, falscher Schlüssel/Kontext, Manipulation, Abschneiden und Abbruch.
- `npm run test:vault`: vorhandene KDBX-/PRF-Verträge weiter grün.
- Echter Chromium-Browser mit virtuellem PRF-Authenticator: Einrichtung, Upload, Vorschau, bytegleicher Originaldownload, Sperren, Passkey-Unlock, Recovery, Papierkorb/Wiederherstellen, Sperre beim Verlassen. Koexistenz mit einem bestehenden Vault-Handle durch erneute erfolgreiche PRF-Ableitung nachgewiesen. Kein Test eines physischen Authenticators in diesem Schritt.
- Unabhängiger Quellreview: LP-1 (gemeinsamer Passkey-Handle) und LP-2 (unveröffentlichte Objekte) behoben und nachgeprüft. Streaming-Anschluss ebenfalls geprüft.

Die Migrationen heißen nach Abstimmung mit dem Gedächtnis-Agenten `072_photo_albums.sql` und `073_photo_locked.sql`. Der damalige Bericht enthielt noch keine Installation oder Veröffentlichung;
er ist kein Beleg über den heutigen Laufzeitstand.
