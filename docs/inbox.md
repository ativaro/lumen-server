# Lumen Inbox

Die gemeinsame Panorama-Oberfläche bietet Post, Kalender, persönliche Aufgaben,
Kontakte, Regeln, Konten und Einstellungen. Desktop und Mobile verwenden dieselben
Serverdaten und Fachfunktionen. Änderungen in dieser Quelle sind erst nach der
zugehörigen Installationsabnahme auf einem Server verfügbar.

## Post und Versand

Eigene IMAP-/SMTP-Konten bleiben privat. Mailserver werden durch den Administrator
mit Host, Port und TLS-Verfahren freigegeben. Gespeicherte Zugangsdaten sind an
Konto und Besitzer gebunden und mit dem separaten Dienstschlüssel verschlüsselt;
der Serverbetreiber kann sie entschlüsseln. Ein anderer Server oder Benutzername
verlangt eine erneute Passworteingabe. Verbindungsprüfungen versenden keine Mail.

Post unterstützt Anbieterordner, Suche, Auswahl/Alles auswählen, gelesen/ungelesen,
Favoriten, Verschieben, Archiv, Spam und Papierkorb. Spezialordner werden unter
Konten zugeordnet. Verschieben verwendet nur bestätigtes IMAP MOVE mit UIDPLUS;
ein unklarer Vorgang wird nicht wiederholt. Ein vollständiger Ordnerabruf lädt
höchstens 200 Ordner; Nachrichten werden seitenweise geladen. Regeln und
Benachrichtigungen arbeiten in begrenzten Batches und behalten ihren Fortschritt.

Antworten, Allen antworten und Weiterleiten erstellen einen bearbeitbaren Entwurf.
CC/BCC, Signatur, lokale Anhänge und bewusst ausgewählte Originalanhänge erscheinen
in der Versandprüfung. Speichern versendet nichts. Die persönliche Freigabe bindet
die angezeigte Entwurfsversion, Anhänge, das Konto und die aktuelle Gerätefreigabe.
Sofortiger und geplanter Versand laufen über die vorhandene Hintergrundwarteschlange.
Ein wartender Versand lässt sich bis zum Sendebeginn aufheben.

SMTP-Daten und Anhänge werden blockweise übertragen. Speicherbudget, tatsächlicher
freier Speicher und das vom Mailanbieter veröffentlichte Größenlimit bleiben
verbindlich. Eine bekannte Ablehnung vor DATA führt zur erneuten Prüfung; ein
Verbindungsabbruch nach möglichem Sendebeginn bleibt unklar und wird niemals
automatisch erneut gesendet. „Vom Mailserver angenommen“ bestätigt keine Zustellung.
Der Versandverlauf in Inbox ist unabhängig vom Gesendet-Ordner des Anbieters.
Gesendete Anhänge bleiben als private Kopien gespeichert; das Verwerfen eines
offenen Entwurfs gibt dessen Anhangspeicher über die bestehende GC frei.

## Nachricht und Anhänge

Header, Text und MIME-Teile werden getrennt abgerufen. Nachrichtentext ist auf einen
sichtbar gekennzeichneten Auszug begrenzt (512 KiB kodierter MIME-Teil, maximal
120.000 dargestellte Zeichen). Große Anhänge verhindern das Lesen der Mail nicht.
Anhanggrößen aus der Mailstruktur sind Übertragungsgrößen einschließlich Kodierung.
Downloads verwenden feste Blöcke, UIDVALIDITY und erneute Rechteprüfungen.

HTML wird als Text dargestellt; Skripte werden nicht ausgeführt. Externe Bilder
bleiben zunächst aus. Nach ausdrücklichem Laden beziehungsweise gespeichertem Opt-in
holt ein Same-Origin-Endpunkt nur bekannte öffentliche HTTPS-Bildadressen ab.
Keine Cookies, Weiterleitungen oder privaten Netzwerkziele; unterstützte Rasterbilder
sind für diese Vorschau auf 8 MiB begrenzt.

Reader öffnet eine ausdrücklich erstellte Drive-Kopie im bestehenden Reader.
Eine Projektübergabe verknüpft die Kopie; sie ändert deren Zugriffsrechte nicht.
Die Quelle bleibt für den ursprünglichen Besitzer erreichbar. Geteilte Dateien
verraten anderen Lesern keine private Inbox-Quellenkennung. Notes übernimmt eine
eigene Notiz mit zunächst ausgeschaltetem Lumen-Zugriff. Projektaufgaben und
Gespräche übernehmen bewusst bestätigten Text samt Rückweg. Ein bloßer Projektlink
erteilt keinen Postfachzugriff. Jeder Zielbereich benötigt seine eigene
Gerätefreigabe.

## Lumen, Regeln und Hinweise

Zusammenfassen, Antwort vorbereiten und Nächste Schritte starten normale
Textverarbeitungsaufträge ohne Werkzeuge. Der Auftrag enthält einen ausdrücklich
markierten Mailauszug, keine Zugangsdaten oder automatisch geladenen Anhänge.
Konto-, Geräte- und Opt-in-Widerruf werden vor der Ausführung und Veröffentlichung
erneut geprüft. Ergebnisse werden als Vorschläge angezeigt; kein automatischer
Versand und keine automatische Aufnahme ins Gedächtnis.

Regeln unterstützen Absender, Betreff und Anhangname sowie Verschieben,
Wichtig markieren und Wiedervorlage am nächsten Morgen. Vorschau verändert nichts.
Aktivierung und Bearbeitung beginnen bei künftig eintreffender Post.
Regeln laufen in festgelegter Reihenfolge; unklare Wirkungen und ein Wechsel der
UIDVALIDITY pausieren die Verarbeitung zur Prüfung.

Optionale Hinweise betreffen neue Post, Antworten, Wiedervorlagen und native
Kalendererinnerungen. Ruhezeiten verschieben die Ausgabe, stabile Quellschlüssel
verhindern Wiederholungen. Bestehende Zustellkategorien werden nicht umgestellt.
Automatische Analyse ist ein eigenes Opt-in. Polling, Zeitzone, Wochenbeginn,
Standardkonto und externe Bilder sind unter Einstellungen steuerbar.

## Grenzen und Anschluss

Google und Microsoft verwenden derzeit die vorhandenen IMAP-/SMTP- beziehungsweise
CalDAV-Verbindungen, sofern der Anbieter diese für das Konto unterstützt.
Ein direkter OAuth-Anmeldeweg ist nicht enthalten. Proton benötigt eine vom Server
erreichbare, vertrauenswürdig abgesicherte Proton Bridge; die persönliche
Desktop-Bridge wird nicht automatisch exponiert.

Native und externe Kalender sind im [Kalendervertrag](calendar-contract.md)
beschrieben. Private Konten, Kontakte, Einstellungen und Mailreferenzen erhalten
RLS-Schutz. Gemeinsame Kalender benötigen eine Einladung und deren Annahme.
Bestehende Benutzerinhalte werden durch die neuen Inbox-Migrationen nicht
verschoben oder neu zugeordnet.

Quellen: [Python IMAP](https://docs.python.org/3/library/imaplib.html),
[Python SMTP](https://docs.python.org/3/library/smtplib.html),
[IMAPClient](https://imapclient.readthedocs.io/),
[Proton Bridge](https://proton.me/support/imap-smtp-and-pop3-setup).
