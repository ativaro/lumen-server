# Inbox: private Mailkonten

Vertrag: Mailkonten gehören ausschließlich zum angemeldeten Benutzerkonto; IMAP ausschließlich lesend,
SMTP nur nach Freigabe eines unveränderlichen Entwurfs im Browser. Das Modell kann
Entwürfe vorschlagen, nicht senden. Keine automatische Übernahme von Mails als
Gedächtnis. Geräte brauchen eine zusätzliche, standardmäßig deaktivierte Inbox-
Berechtigung. Serverseitig gespeicherte Zugangsdaten nutzen den separaten
Dienstschlüssel und bleiben für den Betreiber entschlüsselbar.

Ein Administrator erlaubt konkrete Host-/Port-/TLS-Kombinationen. DNS wird vor
jeder Verbindung geprüft und die geprüfte IP benutzt; Zertifikat und Hostname
bleiben verbindlich. STARTTLS muss vor Anmeldung erfolgreich sein. Kein Klartext,
kein Zertifikats-Bypass und keine vom Nutzer benannte CA-Datei auf dem Server.
IMAP verwendet UID + UIDVALIDITY, BODY.PEEK und EXAMINE; keine Lösch-/Flagbefehle.
Antworten, MIME-Inhalt, Anzahl und Laufzeit sind begrenzt. HTML wird als Text
angezeigt, lädt keine Bilder und führt keine Skripte aus.

SMTP-Freigabe beansprucht den Entwurf einmalig und persistiert den Sendebeginn vor
der Netzwerkanfrage. Verbindungsabbruch oder Serverausfall nach Sendebeginn bleibt
unklar und wird nicht erneut gesendet. „Vom Mailserver angenommen“ behauptet
keine Zustellung beim Empfänger. Widerruf blockiert neue Verbindungen/Freigaben;
eine bereits übertragene Nachricht kann nicht zurückgerufen werden.

Erste Abnahme: synthetischer IMAP-/SMTP-Server mit echtem TLS, Header-/MIME-Grenzen,
UID-Wechsel, fremde Konten, Gerätewiderruf, parallele Sendefreigabe und unklare
Übertragung. UI: Konto, Posteingang, Nachricht, Entwurf, konkrete Sendefreigabe,
DE/EN und 390/768/1440 px. Der inzwischen vorhandene CalDAV-Weg wird im
[Kalendervertrag](calendar-contract.md) separat beschrieben.

Proton Mail benötigt eine erreichbare Proton Bridge. Die persönliche Desktop-
Bridge wird nicht automatisch exponiert, installiert oder kopiert. Die normale
Serveranbindung benötigt ein vom Server erreichbares TLS-Ziel mit vertrauenswürdigem
Zertifikat; localhost des Desktops ist nicht localhost des Containers.

Quellen: [Python IMAP](https://docs.python.org/3/library/imaplib.html),
[Python SMTP](https://docs.python.org/3/library/smtplib.html),
[Proton Bridge](https://proton.me/support/imap-smtp-and-pop3-setup).

## Ausgewählte Anhänge

Nachrichtendetails zeigen Dateinamen und dekodierte Größe der MIME-Anhänge.
Erst ein Klick lädt den ausgewählten Anhang. Download verwendet die stabile
Nachrichtenkennung/UIDVALIDITY und prüft Konto und freigegebenes TLS-Ziel erneut.
Die gesamte Nachricht bleibt auf 2 MiB begrenzt; größere Nachrichten werden
mit einem verständlichen Verweis auf das Mailprogramm abgewiesen.
Anhänge werden als Download mit `application/octet-stream`, `nosniff`,
`no-store` und Sandbox geliefert, niemals als HTML ausgeführt.
Keine automatische Speicherung im Lumen-Gedächtnis oder Serverdateibereich.
Echte TLS-/STARTTLS-Tests prüfen binäre Bytegleichheit; UI prüft Unicode-Namen,
explizite Auswahl, sichtbaren Widerrufsfehler und DE/EN bei 390/768/1440 px.

## Mailordner

Ordner laden zeigt bis zu 200 auswählbare IMAP-Ordner. Native Auswahl, Inhalt
und Anhänge verwenden denselben undurchsichtigen Ordnerbezeichner plus UID und
UIDVALIDITY. Sonderzeichen, Leerzeichen, IMAP-UTF-7 und literale Ordnernamen
bleiben erhalten; Kontrollzeichen und überlange Namen werden verworfen.
EXAMINE/BODY.PEEK bleiben lesend. Der Wechsel leert die vorherige Auswahl.
MCP bietet `lumen_inbox_folders` sowie eine optionale Ordner-ID beim Nachrichtenlesen.
Eigene Inbox-Gerätefreigabe und erneute Rechteprüfung gelten unverändert.
