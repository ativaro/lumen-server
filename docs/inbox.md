# Lumen Inbox

Die gemeinsame Panorama-Oberfläche bietet Post, Kalender, persönliche Aufgaben,
Kontakte, Regeln, Konten und Einstellungen. Desktop und Mobile verwenden dieselben
Serverdaten und Fachfunktionen. Änderungen in dieser Quelle sind erst nach der
zugehörigen Installationsabnahme auf einem Server verfügbar.

## Aufbau (Entwurf vom 21.11.2026)

Post, Kalender, Aufgaben und Kontakte stehen als Umschalter neben dem Titel.
Regeln, Konten, Einstellungen und „Offline lesen“ liegen im Menü „Einrichten“.
Links stehen in der Post nur „Neue Nachricht“, vier Ordner (Posteingang,
Entwürfe, Gesendet, Archiv), „Weitere Ordner“ mit den sieben übrigen und das
Mailkonto. Suche, Filter, Abgleichstand und das Listen-Menü (Aktualisieren,
Tastenkürzel, Mailordner, Label, gespeicherte Suchen) gehören zur Liste. Die
Sammelaktionen erscheinen, sobald eine Mail angehakt ist. Auf breiten Ansichten
bleibt die Liste neben der geöffneten Mail; unter 1000 Pixeln ist eine Ansicht
zur Zeit zu sehen, mit „Nachrichten“ als Rückweg.

Betreff, Absender, Aktionen und Mail teilen eine mittige Spalte von höchstens
1040 Pixeln (seit 24.11.2026; vorher 760). Eine Mail mit fester Breite, etwa ein
Newsletter mit 600 Pixeln, wird vergrößert, bis sie die Spalte füllt, höchstens
1,5-fach und nie so weit, dass etwas abgeschnitten würde. Eine Mail ohne feste
Breite und eine Textmail lesen sich in ihrer eigenen Größe mit höchstens rund
820 Pixeln Zeilenlänge. Ist die Mail breiter als die Spalte, wird sie wie bisher
verkleinert. Vorne stehen „Antworten“ (daneben „Allen antworten“ und
„Weiterleiten“), „Mit Lumen besprechen“, Archivieren, Papierkorb und
„Später / Nachfassen“; alles Weitere steht im Menü „Mehr“. Ausgeblendete und
fehlgeschlagene Bilder behalten ihren Platz als ruhige Fläche; „Bilder laden“
steht über der Mail, ein fehlgeschlagenes Bild bietet „Erneut laden“.

„Immer so machen …“ im Menü „Mehr“ nimmt einen Satz entgegen, lässt Lumen
daraus eine Regel entwerfen (derselbe Vorschlagsweg wie „Mit Lumen anpassen“)
und speichert sie pausiert mit dem Absender und dieser Mail als Beispiel.
Getestet und eingeschaltet wird sie anschließend in der geöffneten Regel.

Unter den Aktionen nennt die geöffnete Mail, was an ihr hängt
(`GET /api/inbox/messages/{id}/links`, nur eigene Zeilen, sonst 404): die Regel,
die für diese Mail gelaufen ist (ohne Testläufe), mit Weg zu ihrem Verlauf, und
unter „Verknüpft“ die aus der Mail angelegten Aufgaben, Termine, Notizen,
Projektverweise, Projektaufgaben, Gespräche und abgelegten Anhänge. Übergaben
werden aus ihren Belegen gelesen; ein später gelöschtes Ziel bleibt deshalb als
Verweis stehen. Geräte ohne Code-Recht sehen die Verweise ohne die Regelzeile.

## Öffnen ohne Wartezeit (24.11.2026)

Jeder Abruf beim Mailserver kostet Verbindung, Anmeldung und Ordnerwahl, auf
Prod gemessen rund 1,2 Sekunden. Die Liste holt deshalb die Mails, die als
Nächstes geöffnet werden dürften (ab der offenen Mail abwärts, sonst vom Anfang
der Liste, bis 25 Stück), im Hintergrund voraus: je fünf in einer
Mailserver-Sitzung über `GET /api/inbox/messages/ahead?ids=…` (höchstens acht
Verweise eines Ordners, Rechte wie beim Einzelabruf, nichts wird als gelesen
markiert). Sie liegen nur im Arbeitsspeicher der geöffneten Seite (höchstens 64
Mails und 16 MB, wie bisher); es gibt keinen neuen Speicher auf dem Server.
Eine so vorgehaltene Mail erscheint beim Klick sofort, ihr Zustand (Labels,
Wiedervorlage) wird danach vom Server nachgezogen. „Als gelesen markieren“ läuft
nach dem Anzeigen und hält die Mail nicht mehr auf. Alles, was das Postfach
anspricht, läuft im Browser in einer Reihe, Nutzeraktionen vor dem Vorausholen.
Bilder einer Mail warten am Server auf einen der vier Abrufplätze (bis 20
Sekunden), statt beim fünften gleichzeitigen Abruf sofort abgelehnt zu werden.

Seit 30.11.2026 kommen die ersten fünf Mails einer frisch geöffneten Liste
gleich mit ihr: `GET /api/inbox/accounts/{id}/messages?…&ahead=5` liest in
derselben Mailserver-Sitzung ihre Struktur in einem Befehl und ihre Textteile in
einem Befehl je Art von Mail (meist einer) und gibt sie unter `ahead` als
vollständige Mails zurück, wie der Einzelabruf. Grenzen: höchstens fünf Mails,
2 MB Text und 2 Sekunden; Anhänge werden nicht gelesen, `BODY.PEEK` markiert
nichts als gelesen, und was nicht passt, holt der Browser wie oben voraus. Eine
während des Öffnens eintreffende Mail rückt über den Abgleich in die Liste und
wird ebenso vorausgeholt. Bisher brauchten die fünf eine zweite Sitzung nach der
Liste: Im Test mit nachgestellter Anmeldung (1 s, 40 ms je Befehl) sind sie nach
1,5 statt 3,6 Sekunden lesbar; die Liste erscheint dafür 0,16 Sekunden später.

## Im Gespräch

„Mit Lumen besprechen“ an der geöffneten Mail (in den übrigen Bereichen „Mit
Lumen“ im Kopf) öffnet das zunächst ausgeblendete Gespräch. Auf breiten Ansichten
steht es rechts neben dem geöffneten Inhalt, auf Höhe seines Anfangs.
Ausblenden erhält Gespräch und ungespeicherte Eingaben. Auf schmalen
Ansichten wechseln „Inhalt“ und „Lumen“ zwischen den beiden Flächen. Das
aufgeklappte Aktionsmenü verschiebt weder den „Mehr“-Knopf noch den Mailtext.
Es bietet „In Notes speichern“, „Zum Projekt hinzufügen“, „Aufgabe erstellen“,
„Termin erstellen“ und „Projektaufgabe erstellen“ über die vorhandenen
Weitergaben. Notes übernimmt die Mail als Kopie, das Projekt erhält einen
privaten Link zum Original. Die Aktionen im Lumen-Gespräch beziehen sich dagegen
auf dessen Ergebnis.

Post, Kalender, Aufgaben, Kontakte, Regeln, Konten und Einstellungen verwenden
denselben Gesprächsbaustein. Gespeicherte ausgewählte Inhalte werden serverseitig
unter den aktuellen Rechten aufgelöst; noch nicht gespeicherte Eingaben und
Kontopasswörter werden nicht an das Modell übergeben. Der Gesprächsverlauf bleibt
dem jeweiligen Inhalt zugeordnet. Er verwendet normale persönliche
Assistant-Aufträge mit Tools/Skills, Streaming und den bestehenden Freigaben.
Gerätesitzungen benötigen sowohl Inbox- als auch Auftragsrechte. Worker prüfen
ursprüngliche Gerätefreigaben und aktuelle Quellen unter RLS erneut. Die internen
Inbox-Kontextkopien können nicht über öffentliche Kontextparameter gefälscht werden.
Sie werden intern vererbt und nicht als zusätzliche öffentliche Anhangsart
ausgegeben. Bestehende native Chats können das Gespräch mit ihrem gewohnten
Anhangsvertrag fortsetzen; der Quellenverweis führt zurück zu Inbox.
Es gibt kein neues Datenmodell und keine Umschreibung vorhandener Daten.
Die abgeschlossene private Kontextkopie bleibt im Verlauf lesbar und ausblendbar,
wenn das Original entfernt wird. Jede erneute Ausführung prüft die Quelle erneut;
die aktuellen Inbox-/Auftragsrechte des lesenden Geräts bleiben Voraussetzung.

„In Notes“ speichert die bearbeitbare Antwort mit Quellenverweis und zunächst
ausgeschaltetem Lumen-Zugriff. „Projekt zuordnen“ verknüpft den Originalinhalt;
es verleiht Projektmitgliedern keinen Postfachzugriff. Beide Schritte sind
zurücknehmbar; Notes verwendet den bestehenden Papierkorb. „Werkzeug“ bietet
die tatsächlich gespeicherten Code-Werkzeuge an. Lumen liest die ausgewählte
Fassung mit `lumen_tool_read` und verwendet ihre Anleitung im selben Gespräch,
ohne einen zweiten Modellauftrag zu starten. Änderungen am Werkzeug und
entzogene Code-Rechte werden abgewiesen. Anhänge sind über
`lumen_inbox_attachment_read` im gemeinsamen isolierten Dokumentleser zugänglich.

## Schreiben und Antworten

Antworten öffnen direkt unter der Originalmail; das Original bleibt aufklappbar.
Neue Nachrichten haben einen ruhigen Schreibplatz. Beide verwenden denselben
Editor mit Fett/Kursiv, Anhängen, Cc/Bcc und direktem **Senden**. Der separate
Schritt „Speichern und prüfen“ entfällt. „Senden“ gibt genau die angezeigte,
zuletzt gespeicherte Revision einschließlich Empfängern, Konto und Anhängen frei.

Eingaben werden nach kurzer Schreibpause automatisch gespeichert, auch mit noch
unvollständigen Empfängern. Unvollständige Adressen blockieren den Versand.
Schließen behält den Entwurf. Bei Speicherfehlern bleiben Eingaben sichtbar und
Quellenwechsel gesperrt; bestätigte Speicherung überschreibt keine inzwischen
weitergeschriebenen Zeichen. Wiederholungen nach verlorenen Antworten verwenden
dieselbe ID und Revision. Konkurrierende Änderungen werden abgewiesen.

Direkter Versand erhält ein echtes Fenster von acht Sekunden zum Zurücknehmen; erst
danach darf der Worker senden. „Später senden“ bleibt optional. Der Entwurf im
Papierkorb behält Text und Anhänge und lässt sich wiederherstellen. Bereits
begonnener oder unklarer Versand wird nicht automatisch erneut ausgelöst.

Lumen ist zuschaltbar. Beim Schreiben liest der normale Assistant-Auftrag die
aktuell gespeicherte Entwurfsfassung; laufende Eingaben werden davor gespeichert.
Bcc-Adressen gehen nicht in diesen Gesprächskontext. Ein Ergebnis wird erst mit
„In Nachricht übernehmen“ in den Editor kopiert. Es sendet keine Mail. Beim
Lesen öffnet „Als Antwort bearbeiten“ denselben Inline-Editor. Kurzanalysen bleiben
rechts unter „Frühere Kurzanalysen“ erhalten. Serverbestätigung bedeutet Annahme
durch den Mailserver, keine bestätigte Zustellung beim Empfänger.

## Mailkonto einrichten

Unter Konten → Konto hinzufügen beginnt die Einrichtung mit der E-Mail-Adresse.
Bluewin, Infomaniak, iCloud und Gmail haben dokumentierte TLS-Vorgaben; bekannte
Adressdomains werden erkannt. Für eigene Domains lässt sich der Anbieter wählen.
Kontoname und Benutzername entsprechen zunächst der Adresse. Abweichende Angaben
und eigene Serverports stehen unter Weitere Einstellungen. Bei einem anderen
Anbieter können Administratoren die Server direkt im selben Ablauf angeben;
Nichtadministratoren verwenden ausschliesslich bereits freigegebene Ziele.
Beim ausdrücklichen Verbinden werden fehlende Ziele nur mit Administratorrechten
über den bestehenden Freigabeweg eingerichtet. Empfang und SMTP-Anmeldung werden
geprüft, ohne eine Nachricht zu senden. Bei Prüfungsfehlern bleibt das gespeicherte
Konto unter Verwalten korrigierbar. Zugangsdaten werden nicht im Browser gespeichert.

Google/Microsoft verwenden die vorhandene OAuth-Registrierung, wenn sie eingerichtet
ist. Im normalen Browser öffnet der erste Anmeldeklick den Anbieter; danach bleibt
eine ausdrückliche Bestätigung des erkannten Kontos. Der Kontoname ist optional.
Die direkte Anmeldung bleibt auch ohne fertige Registrierung sichtbar und erklärt
die einmalige Servereinrichtung; es gibt keinen automatischen Wechsel zur
Passworteingabe. Ein Google-App-Passwort ist nur als ausdrücklich gewählte
Alternative möglich, sofern der Google-Account es unterstützt. Microsoft/Outlook hat keinen Basic-Auth-Ersatzweg.
Eine fehlende Anbieterregistrierung muss weiterhin vom Serverbetreiber eingerichtet
werden; diese Änderung registriert keine externe Anwendung und hinterlegt keine
neuen Client-Secrets. Nach erfolgreicher Anbieteranmeldung öffnet der Browser direkt
**Inbox → Konten** zur Bestätigung der erkannten Adresse. Am Desktop oder Handy
wechselt man vom externen Browser in das ursprüngliche Lumen-Fenster zurück.
Dort sind offene Bestätigungen auch nach dem Neuladen unter **Konten** sichtbar.
Nur die Lumen-Sitzung, in der die Anmeldung gestartet wurde, kann sie anzeigen
oder abschließen. Die Frist beträgt zehn Minuten ab Start.

Verbindungseinstellungen, Signatur und Spezialordner bestehender Konten sind
eingeklappt. Bestehende Werte und Zugangsdaten werden dadurch nicht verändert.

Anbieterdokumentation, geprüft am 29.10.2026:
[Swisscom](https://www.swisscom.ch/de/privatkunden/hilfe/e-mail/einrichten.html),
[Infomaniak](https://www.infomaniak.com/en/support/faq/521),
[Apple](https://support.apple.com/102525),
[Google](https://support.google.com/accounts/answer/185833),
[Microsoft](https://support.microsoft.com/en-us/outlook/pop-imap-and-smtp-settings-for-outlook-com).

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
direkt im Editor. Automatisches Speichern versendet nichts. Die persönliche Freigabe bindet
die angezeigte Entwurfsversion, Anhänge, das Konto und die aktuelle Gerätefreigabe.
Sofortiger und geplanter Versand laufen über die vorhandene Hintergrundwarteschlange.
Ein wartender Versand lässt sich bis zum Sendebeginn aufheben.

SMTP-Daten und Anhänge werden blockweise übertragen. Speicherbudget, tatsächlicher
freier Speicher und das vom Mailanbieter veröffentlichte Größenlimit bleiben
verbindlich. Eine bekannte Ablehnung vor DATA führt zur erneuten Prüfung; ein
Verbindungsabbruch nach möglichem Sendebeginn bleibt unklar und wird niemals
automatisch erneut gesendet. „Vom Mailserver angenommen“ bestätigt keine Zustellung.
Der Versandverlauf in Inbox ist unabhängig vom Gesendet-Ordner des Anbieters.
Gesendete Anhänge bleiben als private Kopien gespeichert. Entwürfe im Papierkorb
behalten Text und Anhänge und können wiederhergestellt werden.

## Anhänge auswählen und Adressen ergänzen

„Anhängen“ öffnet die gemeinsame Auswahl: Dateien oder Ordner vom Gerät und
Lumen Drive mit Ordnerbaum, Suche, Mehrfachauswahl und angezeigten ausgewählten
Dateien. Geräteordner liefern einzelne Dateien; es wird kein ZIP erzeugt und
kein lokaler Ordnerpfad versendet. Die native Ordnerauswahl erscheint nur, wenn
der Browser sie unterstützt. Der normale Dateidialog bleibt immer verfügbar.

Drive verwendet den vorhandenen paginierten Bestand. Eine Mailkopie entsteht
serverseitig aus der gewählten, berechtigten Dateifassung mit geprüfter Größe und
SHA-256. Sie läuft durch dieselbe verschlüsselte Anhangsablage wie lokale Uploads.
Original, Version und Revision werden als Herkunft im privaten Entwurf erhalten;
das Original bleibt unverändert. Die Kopie bleibt ein eigener Mail-Anhang.
Wiederholungen derselben Auswahlkennung erzeugen keine doppelte Kopie. Ein
Gerät benötigt zusätzlich zur Inbox-Freigabe seine bestehende Drive-Freigabe;
fehlende Freigaben lassen sich aus der Fehlermeldung öffnen.

An, Cc und Bcc vervollständigen aus persönlichen Kontakten und bekannten Absendern
bereits geladener Nachrichten nicht widerrufener Mailkonten. Namen und Adressen
werden zusammengeführt; eigene Konto-Adressen, ungültige Adressen und Duplikate
entfallen. Auswahl per Klick, Pfeiltasten und Enter; Escape schließt die Liste.
Die Ergänzung berücksichtigt die Empfängerposition und zitierte Namen mit Komma.
Es gibt keinen LLM-Aufruf, keinen neuen Kontakte-Import und keinen Postfachabruf
pro Tastendruck. Noch unbekannte Absender erscheinen, sobald die zugehörigen
Nachrichten über die normalen Inbox-Wege geladen wurden. Rechte und Fremdzugriff
werden bei jeder Suchanfrage erneut geprüft.

## Nachricht und Anhänge

Header, Text und MIME-Teile werden getrennt abgerufen. Nachrichtentext ist auf einen
sichtbar gekennzeichneten Auszug begrenzt (512 KiB kodierter MIME-Teil, maximal
120.000 dargestellte Zeichen). Große Anhänge verhindern das Lesen der Mail nicht.
Anhanggrößen aus der Mailstruktur sind Übertragungsgrößen einschließlich Kodierung.
Downloads verwenden feste Blöcke, UIDVALIDITY und erneute Rechteprüfungen.

HTML wird in einem isolierten, skriptlosen Maildokument dargestellt. Externe Bilder
bleiben zunächst aus. Nach ausdrücklichem Laden beziehungsweise gespeichertem Opt-in
holt ein Same-Origin-Endpunkt nur bekannte öffentliche HTTPS-Bildadressen ab.
Keine Cookies oder privaten Netzwerkziele; bis zu drei HTTPS-Weiterleitungen werden vor jedem Abruf erneut auf öffentliche Ziele geprüft. Unterstützte Rasterbilder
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

Frühere Kurzanalysen (Zusammenfassen, Antwort vorbereiten und Nächste Schritte)
bleiben normale Textverarbeitungsaufträge ohne Werkzeuge. Das aktuelle „Mit Lumen“-
Gespräch nutzt dagegen die regulären Tools/Skills. Der Auftrag enthält einen ausdrücklich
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
Kalendererinnerungen. Die Ruhezeit von Lumen Notification verschiebt die Ausgabe, stabile Quellschlüssel
verhindern Wiederholungen. Bestehende Zustellkategorien werden nicht umgestellt.
Automatische Analyse ist ein eigenes Opt-in. Polling, Zeitzone, Wochenbeginn,
Standardkonto und externe Bilder sind unter Einstellungen steuerbar.

## Grenzen und Anschluss

HTML-Mails behalten ihr Originaldesign mit Tabellen, Schriften, Farben und Bildpositionen in einem separaten, gleichursprünglichen Dokument. Der leere Rahmen `/inbox-message.html` ist skriptlos und per Sandbox/CSP isoliert; fremde Skripte, Formulare, Frames, aktive Attribute und unsichere Links werden entfernt. Nur bereits freigegebene Bildadressen erhalten Blob-URLs aus dem geschützten Serverabruf. Externe Stylesheets, Schrift-Downloads, direkte Remote-Bilder und Verbindungen aus dem Maildokument bleiben gesperrt. Lumen-Bedienelemente liegen außerhalb der Mail. Textauswahl für Compose bleibt erhalten.
Titel, Absender und Mailrahmen beginnen links an derselben Linie. Automatisch geladene oder einzeln freigegebene Bilder bleiben ausschließlich im begrenzten RAM-Cache des offenen Kontos; beim Kontowechsel wird er geleert. Bildfehler lassen sich erneut versuchen. Feste Newsletterbreiten werden bei Bedarf auf die verfügbare Ansicht verkleinert.
Tabellen und per Mail-CSS ausgeblendete Vorschauen behalten ihr ursprüngliches Verhalten. Mailköpfe werden in einer begrenzten
Sammelanfrage gelesen. Bereits geladene Nachrichten werden beim Wechsel innerhalb
des offenen Postfachs aus dem vorhandenen Arbeitsspeicher wieder angezeigt;
Kontowechsel und entfernte Listeneinträge behalten diese Inhalte nicht zugänglich.

Google und Microsoft bieten eine direkte Anmeldung unter Konten. Inbox öffnet den
Systembrowser; nach der Anmeldung wird die erkannte E-Mail-Adresse in der ursprünglichen
Inbox-Sitzung ausdrücklich bestätigt. Passwortanmeldung und CalDAV bleiben für andere
Anbieter verfügbar. Die direkte Anmeldung verbindet zunächst das Mailkonto;
native private/gemeinsame Lumen-Kalender sind unabhängig davon verfügbar.
Proton benötigt eine vom Server
erreichbare, vertrauenswürdig abgesicherte Proton Bridge; die persönliche
Desktop-Bridge wird nicht automatisch exponiert.

### Google-/Microsoft-Anwendung registrieren

Die Serververwaltung registriert eine vertrauliche **Web-Anwendung** beim jeweiligen
Anbieter. Die genauen Rücksprungadressen zeigt Inbox unter „Servereinrichtung“:
`<LUMEN_ORIGIN>/api/inbox/oauth/callback/google` und entsprechend `/microsoft`.
Produktion und Staging benötigen jeweils ihre exakte registrierte HTTPS-Adresse.
Client-ID und Client-Secret gehören in die geschützte Serverkonfiguration, niemals
in Web-/Mobile-Bundles oder Git. Compose reicht folgende Werte an API und Worker weiter;
bei Kubernetes werden sie aus einem geschützten Secret als Umgebungsvariablen eingebunden:

* `LUMEN_INBOX_GOOGLE_CLIENT_ID`, `LUMEN_INBOX_GOOGLE_CLIENT_SECRET`
* `LUMEN_INBOX_MICROSOFT_CLIENT_ID`, `LUMEN_INBOX_MICROSOFT_CLIENT_SECRET`
* `LUMEN_INBOX_MICROSOFT_TENANT`: `common` (Standard), `organizations`, `consumers`
  oder die konkrete Tenant-UUID.

Google benötigt `openid email https://mail.google.com/` und Offline-Zugriff.
Der Mail-Scope ist für IMAP/SMTP erforderlich und unterliegt Googles Anforderungen
an eingeschränkte Berechtigungen und gegebenenfalls Verifizierung/Testnutzer.
Microsoft benötigt delegiert `openid email profile offline_access`,
`https://outlook.office.com/IMAP.AccessAsUser.All` und
`https://outlook.office.com/SMTP.Send`. IMAP/SMTP AUTH müssen für das Postfach
und den Tenant erlaubt sein. Ein erfolgreiches OAuth-Login ersetzt diese Anbieterfreigaben nicht.
Lumen prüft explizit zurückgegebene Mail-Berechtigungen beim Code-Austausch und
Token-Erneuern. Reine Identitätsfreigaben werden vor der Kontobestätigung abgewiesen;
bei Verbindungsfehlern nennt der OAuth-Weg die Anbieter-/Postfachfreigabe statt eines App-Passworts.

Der Server verwendet Code-Austausch mit PKCE/S256, einmaligen Zustand, signierte
OIDC-Identität und Nonce. Der zehn Minuten gültige Vorgang ist an die ursprüngliche
Lumen-Sitzung gebunden; ein Browser-Callback allein legt kein Konto an. Fremde
Identitäten, andere Clients/Tenants, Wiederholungen und doppelte Kontoverbindungen
werden abgewiesen. Zugangstokens und erneuerbare Tokens bleiben mit dem separaten
Serverschlüssel verschlüsselt; erneuerte Tokens werden atomar ersetzt. Bei dieser Anmeldung werden keine Anbieterpasswörter
gespeichert. Mail-Ziele sind auf die Anbieter-Server festgelegt.
Reverse-Proxy-Zugriffslogs dürfen die Query der Callback-Adressen nicht aufzeichnen;
die API entfernt sie vor ihrem eigenen Zugriffslog und liefert eine statische Seite
ohne Ressourcen, Referrer oder Drittanbieter-Skripte.

„Wiederverbinden“ in den Kontoeinstellungen erhält Identität, Signatur, Regeln und
Nachrichtenbezüge. Bereits freigegebene, noch wartende Nachrichten müssen danach
erneut geprüft werden. Entfernen löscht die lokalen Anbieter-Tokens und stoppt
wartende Nachrichten; die Anbieterfreigabe kann zusätzlich beim Anbieter widerrufen
werden. Ein IMAP-/Passwortkonto wird nicht stillschweigend konvertiert.

Native und externe Kalender sind im [Kalendervertrag](calendar-contract.md)
beschrieben. Private Konten, Kontakte, Einstellungen und Mailreferenzen erhalten
RLS-Schutz. Gemeinsame Kalender benötigen eine Einladung und deren Annahme.
Bestehende Benutzerinhalte werden durch die neuen Inbox-Migrationen nicht
verschoben oder neu zugeordnet.

Quellen: [Python IMAP](https://docs.python.org/3/library/imaplib.html),
[Python SMTP](https://docs.python.org/3/library/smtplib.html),
[IMAPClient](https://imapclient.readthedocs.io/),
[Google OAuth](https://developers.google.com/identity/protocols/oauth2/web-server),
[Google XOAUTH2](https://developers.google.com/workspace/gmail/imap/xoauth2-protocol),
[Microsoft OAuth für IMAP/SMTP](https://learn.microsoft.com/en-us/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth),
[Proton Bridge](https://proton.me/support/imap-smtp-and-pop3-setup).

## Gesprächsverläufe

`GET /api/inbox/messages/{identity}/thread` verbindet bekannte Nachrichten desselben erlaubten Kontos über Message-ID, In-Reply-To und References nach RFC5322, niemals allein über Betreff. Angenommene und unklare eigene Antworten verwenden zusätzlich ihre bestehende Quellenbindung. Bereits als Anbieter-Mail vorhandene Kopien werden anhand Message-ID dedupliziert. Das Verzeichnis enthält keine Mailtexte oder Bcc-Adressen; jeder Beitrag wird beim Öffnen erneut über den kanonischen Mail-/Entwurfszugriff gelesen. Aktuell bekannte Header sind ausdrücklich als `coverage=known_headers` gekennzeichnet;100 Beiträge begrenzen die sichtbare Antwort mit `truncated`. Es gibt keine neue globale Konversationen-Datenbank oder Umschreibung bestehender Mails.

`include_folders=true` am normalen Nachrichtenlisten-Endpunkt liefert Ordner und erste Headerseite aus derselben IMAP-Anmeldung. Der aktuelle Kontobereich hält höchstens64 Mailkörper/max16MiB im RAM sowie den vorhandenen begrenzten Bildcache. Beim erneuten Öffnen einer Cachemail werden Quellenrechte frisch geprüft. Kontowechsel/Abmelden leeren die Instanz;401/403/404 leeren Inhalt und Vorschauen. Eine benachbarte Mail wird nach einer Ruhephase ohne Gelesen-Markierung vorbereitet. Providerzugriffe bleiben serialisiert, wartende Vordergrundaktionen werden vor spekulativen Abrufen bedient. Dieser RAM-Cache ist kein Offline-Speicher.

Hintergrundabgleich: Der vorhandene Worker verarbeitet `lumen.inbox.sync` in einer eigenen Queue `inbox-sync`. Pro Durchlauf ein Ordnerverzeichnis oder höchstens 200 Header; keine Nachrichtentexte, Anhänge oder Versandaktionen. Ableitbare UID-/Ordnerstände liegen privat unter RLS in `inbox_sync_state` und `inbox_sync_folders`. Die Einstellung „manuell“ startet nur auf ausdrückliches Aktualisieren. Ein geöffneter Client fragt den lokalen Stand alle fünf Sekunden ab, statt erneut das Providerpostfach zu laden. Entwürfe und Leseposition bleiben erhalten. Nach Freigabeentzug werden Quellen verworfen und eigener ungespeicherter Text sichtbar gesperrt bis zur Wiederverbindung. Ordner über 100000 Nachrichten werden ausdrücklich als unvollständig markiert.

`GET /api/inbox/accounts/{id}/search`: `query`, `sender`, `recipient`, `after_date` (einschließlich), `before_date` (ausschließlich), `status=any|unread|read`, `flagged`, optional `folder` und opaker `cursor`. Suche ist Anbieter-Volltext, nicht nur der bereits gecachte Bestand; maximal fünf Ordner und30 Header je Seite, Folgeseite auch bei zunächst leeren Treffern beachten. Alle Quellverweise laufen durch dieselben privaten Rechteprüfungen. Ordnerliste ist auf200 begrenzt und meldet Begrenzung.

Schreiben: Die gemeinsame Tiptap-Werkzeugleiste unterstützt Formatierung, Listen, Zitate, sichere HTTP(S)/mailto-Links und Undo/Redo. Private Textvorlagen (max30, je6000 Zeichen) liegen in den revisionierten Inbox-Einstellungen und werden als Text an der Einfügestelle ergänzt. Die vorhandene Signatur je Konto kann dort ebenfalls eingefügt werden; vorhandener eigener Text wird dabei nicht ersetzt.

Anhänge: Einfügen/Drop von Rasterbildern im Editor erzeugt private CID-Bildteile; andere Dateien landen als Anhänge. Bildgrenzen10MiB/40MP, geprüfte PNG/JPEG/GIF/WebP; Vorschauen sind kurzlebige Blob-URLs und werden beim Schließen freigegeben. Draft-HTML akzeptiert ausschließlich zum aktuellen Entwurf gehörige Bildkennungen. Der SMTP-Stream verwendet multipart/related innerhalb der HTML-Alternative und bei zusätzlichen Dateien multipart/mixed. Das Entfernen eines Bildanhangs entfernt zuerst seine Textreferenz und speichert per CAS. Drive kann als Dateikopie oder als aktueller geschützter Link eingefügt werden; Links ändern weder Rechte noch Freigaben. Andere Dateitypen bleiben herunterladbare Anhänge.

Empfänger: An/Cc/Bcc verwenden denselben Empfängerbaustein mit einzeln entfernbaren Chips; unbestätigter/ungültiger Text bleibt editierbar und wird vor Versand serverseitig geprüft. Vorschläge priorisieren Favoriten, passende Präfixe und häufige jüngere Korrespondenz; ausschließlich private Kontakte und verbundene Mailkonten. Private Gruppen (max30 mit je100 eindeutigen Adressen) werden unter Kontakte verwaltet und vor Versand in Einzeladressen aufgelöst. Gespeichert in revisionierten Inbox-Einstellungen, ohne Änderung bestehender Kontaktbestände.

Kontakte (G10): Mailheader aus dem laufenden Hintergrundabgleich liefern private Korrespondenzvorschläge unter Kontakte und in der Adressvervollständigung; daraus werden keine eigenen Kontaktzeilen angelegt. Unter „Anbieter-Kontakte“ kann ein vorhandenes Google-Postfach eine eigene zusätzliche Kontakte-Lesefreigabe anfordern. Diese OAuth-Verbindung verwendet eigene verschlüsselte Token, separate Sitzungszuordnung und dieselbe verifizierte Anbieteridentität. Mailzugang, Versandfreigaben und persönliche Kontakte werden nicht verändert. Microsoft-/andere Adressbuchanbieter werden damit nicht als bereits angebunden behauptet.

Google-Kontakte werden über [People connections.list](https://developers.google.com/people/api/rest/v1/people.connections/list/) seitenweise nur lesend geladen; ausschließlich names/emailAddresses/phoneNumbers/organizations. Die [Google-OAuth-Dokumentation](https://developers.google.com/identity/protocols/oauth2/web-server) beschreibt die dafür getrennte Nutzereinwilligung. Die Serverregistrierung muss die People API zulassen. Ein Abgleich zeigt erst einen vollständig geladenen Snapshot; Fehler oder Pausen behalten den vorherigen vollständigen Stand. Die UI führt Seiten nacheinander aus; nach Schließen lässt sich der serverseitig gespeicherte Cursor fortsetzen. Kein behaupteter dauerhafter Provider-Adressbuch-Worker. Max10000 Personen/100 Seiten pro Snapshot, höchstens10 E-Mail-Adressen je Person. Der abgeleitete Kontaktcache hat private RLS, und die Anzeige verändert keine persönlichen Kontakte. Das Trennen entfernt nur diese neue Verbindung und ihren ableitbaren Cache; der Mailzugang bleibt erhalten. Eine echte Google-Kontakte-Freigabe ist gesonderte Nutzerabnahme, keine Behauptung aus den synthetischen OAuth-/Providerprüfungen.

Labels und Suchen (G11): Persönliche Labels werden nur auf ausdrückliche Aktion an der gewählten Mail gespeichert (max20/je100 Zeichen), per privatem Quellenverweis und Revisionsprüfung. Providerabrufe überschreiben sie nicht; das ist keine Umbenennung von IMAP-Ordnern oder Provider-Labels. Die private Labelansicht findet markierte Mails über bekannte Mailordner hinweg. Gespeicherte Suchen hängen an einem eigenen verbundenen Mailkonto, enthalten validierte Suchkriterien und niemals einen flüchtigen Ergebnis-Cursor. Sie lassen sich unter Inbox-Einstellungen entfernen. Neue Tabellen oder Bestandsumschreibungen sind dafür nicht nötig.

„Immer so machen …“ (früher „Regel aus dieser Mail“; „Bausteine selbst bearbeiten“ öffnet weiterhin den Regel-Editor) übernimmt den tatsächlichen Absender, das Konto und einen geprüften privaten Originalverweis. Die neue Vorlage startet pausiert. Die vorhandene Vorschau liest passende Mails, verändert sie aber nicht. Die neue Regelaktion „Mit Label versehen“ arbeitet nur an künftig eintreffender Post; sie erzeugt keine Provider-Schreiboperation. Der Rücklink zum Original bleibt Teil der Regel.

Lesen (G12): Vor-/Zurück-Knöpfe wechseln innerhalb der sichtbaren Ergebnisliste und laden bei Bedarf deren nächste Seite. Optional wird nach Archiv/Papierkorb zur nächsten verbleibenden Mail gewechselt (am Ende zur vorherigen). Tastenkürzel starten ausgeschaltet, sind unter Einstellungen oder der sichtbaren Tastaturhilfe aktivierbar: J/K, R/A/F, E, Entf, S, /, Esc, ?. Eingabefelder, IME-Komposition, offene Dialoge/Menüs, Modifier, gehaltene Tasten und fremd behandelte Ereignisse lösen keine Mailaktion aus. Alle Änderungen laufen über die vorhandenen geprüften Mailaktionen, einschließlich revisionsgebundener Quittungen. Navigation ist bei ungespeichertem Antworttext gesperrt.


## Optionaler Offlinebetrieb (G13)

„Offline“ im Inbox-Kopf bereitet die öffentliche Oberfläche vor und aktiviert erst nach ausdrücklicher Zustimmung eine verschlüsselte lokale Kopie dieses Nutzer-/Browserprofils. Eigene Offline-Passphrase (mindestens12 Zeichen), PBKDF2-SHA256600000, AES256-GCM mit frischem Nonce und Owner/Record-AAD; Schlüssel nicht exportierbar und nur im Speicher. Anmeldedaten und API-Antworten werden nie im Service-Worker-Cache gespeichert. Dieser enthält nur den geschlossenen öffentlichen Assetgraph des Offline-Einstiegs (Umfang im jeweiligen Auslieferungsbeleg).

Kalenderzeiten werden getrennt über „Zeitraum offline speichern“ ausgewählt.
Geöffnete Mailtexte und ausgewählte Kalenderkopien gelten sieben Tage; eigene Entwürfe bleiben bis zur ausdrücklichen Entfernung erhalten.32MiB pro Nutzer verdrängen nur Lesekopien, niemals Entwürfe. Anhänge und externe Bildbytes bleiben online. Sperren und Abmelden entfernen den Schlüssel; Abmelden sperrt auch andere offene Tabs. Browser können lokale Daten verwerfen; eine Offlinekopie ersetzt keine Sicherung. Ohne Passphrase gibt es keinen Wiederherstellungs- oder Klartextfallback.

`/inbox-offline.html` verwendet denselben Texteditor, Empfängerbaustein und sicheren Mailreader. Abgleich prüft jedes Mal die aktuelle Anmeldung, Konto-Freigabe und exakte Serverrevision. Er speichert ausschließlich einen Entwurf, niemals eine Versandfreigabe. Konflikte erhalten lokale und Serverfassung; eine ausdrücklich angelegte reine Textkopie erhält vor dem ersten Request eine feste, wiederverwendbare ID. Formatierung, Antwortverknüpfung und Anhänge verbleiben beim Original. Unterstützter frischer Browserstart ohne Netzwerk ist geprüft; native eingebettete Profilpersistenz benötigt eine eigene Laufzeitabnahme und wird nicht aus Browserunterstützung abgeleitet.

## Gemeinsame Lumen-Werkzeuge (G14)

Der öffentliche feste Skill `lumen-inbox` wird über dieselbe Skill-Entdeckung auf Server und Desktop verteilt. Die normalen privaten Werkzeuge umfassen Konten/Ordner, ordnerübergreifende Anbieter-Suche, Quellen-/Anhanglesen, verbundene Verläufe, tatsächliche Empfängervorschläge/Gruppen, Labels/organisierte Ansichten, private Organisation sowie Antwortentwürfe mit Cc/Bcc und Originalverweis. Regelvorschläge entstehen ausschließlich pausiert. Konten, OAuth-Kontaktfreigaben, lokale Offlinekopien und Versand bleiben persönliche Entscheidungen in der Oberfläche. Es wird kein Anbieter-/Themen-Sonderweg und kein zweiter Modellauftrag verwendet.

Alle Werkzeuge behalten aktuelle Geräte-/Inbox-/Gesprächsaudienzrechte; private Inbox-Inhalte gelangen nicht in freigegebene Projektgespräche. Mobile verwendet dieselben Fähigkeiten mit eigener expliziter Inbox-Freigabe. Bei Quellen-/Regeländerungen gilt derselbe CAS-Schutz wie in der Oberfläche. Aufrufserialisierung erhält ausgelassene optionale Felder, damit etwa eine Labeländerung keine bestehende Nachfass-Erinnerung löscht.

Mailhinweise können unter Hinweise auf persönliche und wichtige Mails begrenzt werden. Die gewählte KI-Anbindung prüft neue Mailtexte und erstellt eine kurze Zusammenfassung; Werbung und Newsletter bleiben still. Die Auswahl ist ausdrücklich einzuschalten. Der Modus alle Mails liest dafür keine Mailinhalte. Ungültige KI-Ergebnisse erzeugen keine ungeprüften Mailhinweise.
