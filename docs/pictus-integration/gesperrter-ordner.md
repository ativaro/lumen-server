# Gesperrter Fotoordner

## Bedienung

Der Ordner ist persönlich. Anzeigen, Download und Zurückverschieben nach Photos erfordern den Passkey oder Wiederherstellungsschlüssel. Beim Verlassen der Ansicht, bei verborgenem Browser-Tab und nach fünf Minuten ohne Eingabe wird gesperrt. Passkeys benötigen einen unterstützten PRF-Authenticator und einen sicheren Ursprung mit gültigem Hostnamen. Verlorene Passkeys und verlorener Recovery-Schlüssel sind zusammen nicht serverseitig zurücksetzbar.

Ausgewählte Photos lassen sich nach einmaliger Einrichtung auch bei gesperrtem Ordner hineinverschieben. Bei bereits eingerichteten Ordnern ist dafür einmaliges Entsperren erforderlich: Der Browser erzeugt einen Einwurfschlüssel. Bestehende Fotos, Passkeys und Wiederherstellungsschlüssel werden dabei nicht umgeschrieben. Neue Ordner erhalten den Schlüssel direkt bei der Einrichtung.

Der Browser verschlüsselt die Originale, Metadaten und Vorschauen, lädt das Ergebnis hoch und vergleicht die zurückgelesenen verschlüsselten Bytes. Erst danach wird die Quelle aus Drive entfernt. Albenzuordnungen, Favoriten, Bildnotizen und Analyseergebnisse werden entfernt; separate Kopien, Notizen und Backups bleiben erhalten. Versionsreihen und aktive Fotoaufträge verhindern weiterhin das Verschieben. Bei Fehlern bleibt die Quelle erhalten.

JPEG, PNG und WebP haben im gesperrten Ordner keine feste 64-MiB-Grenze mehr. Speicherquota, freie Speicherkapazität, die vorhandene Übertragungsfrist und Browserressourcen begrenzen weiterhin die praktisch mögliche Dateigrösse. Das ist keine Änderung der Grenzen anderer Verarbeitungs-, Import- oder Analysefunktionen. Hinzufügen vom Gerät lässt vorhandene Drive-Kopien unverändert. Die Rückübertragung verwendet den vorhandenen Photos-Dateiupload und dessen Formatunterstützung.

## Schlüssel und Format

Der bestehende 256-Bit-Masterschlüssel bleibt durch Passkey-PRF und einen separaten Recovery-Schlüssel geschützt. Der zusätzliche RSA-OAEP-3072-Einwurfschlüssel verwendet SHA-256. Nur der öffentliche SPKI-Schlüssel darf im gesperrten Zustand zum Verschlüsseln dienen. Der private PKCS8-Schlüssel ist durch einen separaten, aus dem Masterschlüssel abgeleiteten AES-256-GCM-Schlüssel verschlüsselt. AAD bindet ihn an den persönlichen Ordner. Einmal gesetzte Einwurfschlüssel sind serverseitig nicht austauschbar; Passkey-Ersatz lässt sie unverändert. Migration 178 ergänzt ausschliesslich eine nullable JSONB-Spalte und verändert keine vorhandenen Fotoobjekte.

Neue Einwürfe verwenden `LMPHOT02`: 24-Byte-Grössenheader, 384 Byte RSA-OAEP-umhüllter zufälliger Fotoschlüssel, verschlüsselte JSON-Metadaten, verschlüsselte JPEG-Vorschau und authentifizierte Originalteile bis 1 MiB. Das Metadatenlängenfeld umfasst die Schlüsselhülle. RSA-Label und AES-GCM-AAD binden Format, Ordner und Asset; AAD zusätzlich Teilnummer und Originalgrösse. Der Fotoschlüssel wird über HKDF kontextgebunden abgeleitet. Jede Verschlüsselung verwendet eine frische Asset-UUID. Vorhandene `LMPHOT01`-Fotos bleiben lesbar, ohne Umverschlüsselung.

Der Server speichert ausschliesslich verschlüsselte Inhalte und Schlüsselhüllen. Er validiert Header, Grösse, Quota, Eigentümerschaft und unveränderliche Asset-IDs. Das bestehende GC-Journal schützt die Veröffentlichung. Der Browser entfernt beim Sperren Schlüsselreferenzen und Vorschau-URLs und bricht laufende Requests ab. Anzahl, Grössen und Zeitpunkte bleiben serverseitig sichtbar. Vertrauenswürdiger ausgelieferter Clientcode und ein nicht kompromittiertes Gerät bleiben Voraussetzung.

Eine Sicherung benötigt Datenbank, Speicherobjekte und den separat aufbewahrten Recovery-Schlüssel. Beim Rollback auf alten Code müssen neue `LMPHOT02`-Objekte erhalten bleiben; alter Code kann sie nicht anzeigen. Das ist kein Anlass, Datenbank oder Fotos automatisch auf den alten Stand zurückzusetzen.

## Prüfung und Auslieferung

Aktueller Stand, konkrete Prüfergebnisse und installierte Revisionen stehen im laufenden Reader-Abnahmebeleg unter „Photos: Einwurf ohne Entsperren“. Synthetische Browserdaten und temporäre Testdatenbanken ersetzen keine Prüfung mit einem physischen Authenticator. Pictus-Tresormigration, Videos und endgültiges Leeren des geschützten Papierkorbs sind nicht Bestandteil dieser Änderung.
