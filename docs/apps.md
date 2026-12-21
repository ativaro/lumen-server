# Weitere Web-Apps

## Projekte

Ein Projekt fasst ausdrücklich ausgewählte Materialien, Gespräche und Aufgaben
zusammen. Es ist keine globale Arbeitsraumauswahl. Inhalte behalten ihr Eigentum
und ihre ursprünglichen Zugriffsrechte; eine Projektmitgliedschaft gibt private
Quellen nicht automatisch frei. Die aktuelle Projektoberfläche verwendet
`/api/project-collections`; bestehende `/api/projects`-Routen bleiben als
Kompatibilität erhalten. Gekoppelte Geräte benötigen zusätzlich die passenden
Projekt- und Quellenfreigaben. [Konto- und Projektmodell](account-resources.md).

Die Oberfläche folgt Lumen Desktop mit Projekten → Vorhaben → Aufgaben und
den Detailansichten Notizen, Material, Aufgabe und Ergebnisse. Revisionen,
Abhängigkeiten, Archiv und dauerhafte Aufträge sind unter [Projekte](projects.md)
beschrieben. Neue Projektentwürfe werden nicht implizit über MCP geteilt.

## Translate

Text übersetzen, umformulieren oder ausschließlich korrigieren. Zielsprache und
Stil sind frei formulierbar; keine sprachabhängigen Wortfilter. `POST /api/translate`
und `lumen_server_translate` legen denselben dauerhaften Auftrag an. Text bis
18.000 Zeichen, idempotente Übermittlung, Status, Vorschau, Kopieren und
Ergebnisdatei im Web. Korrektur behält Originalsprache und Stil. Diese Aufträge
lesen kein zusätzliches persönliches Gedächtnis ein. Qualität und Sprachen hängen
vom gewählten Modell ab; echte Modellinferenz wurde separat qualifiziert.

Zusätzlich ist ein typisierter PDF-Verarbeitungsweg im Quellcode vorhanden:
`POST /api/translate/pdf` lädt eine PDF bewusst hoch, die Queue erzeugt nach
strukturierter Modellübersetzung eine neue PDF samt Layoutbericht.
Original-/Ergebnisvorschau und Download sind in `web/src/compose-pdf.tsx` umgesetzt.
Das ist keine allgemeine Freigabe einer layoutgetreuen PDF-Übersetzung: echte
Provider-Mehrfachbatches, Installation, Desktop-Grenzen und Staging-Abnahme sind
eigene offene Releaseprüfungen. Der vorhandene Textweg bleibt davon unabhängig.
Der PDF-Weg benötigt den separaten freigegebenen Verarbeitungsspeicher
`LUMEN_COMPOSE_SCRATCH` und App-Speicher; kein lokaler Ersatz wird angelegt.
Der PDF-Weg läuft im Dokumentkern: [`lumen-document`](../rust/shared/document-core/README.md).
Der Reader verwendet PDF.js und verändert durch das Lesen kein PDF-Layout.

## Reader

Moderne Word-, Excel-, PowerPoint- und OpenDocument-Dateien (DOCX/DOCM, XLSX/XLSM,
PPTX/PPTM, ODT/ODS/ODP) erhalten eine lesbare Inhaltsansicht. Tabellenblätter und
Folien bleiben erkennbar; „Weiterlesen“ öffnet den folgenden Abschnitt. Dieselbe
Serververarbeitung dient Web, Desktop und Mobile. Originaldateien bleiben erhalten;
die Inhaltsansicht ist kein Office-Editor und keine originalgetreue Seitenvorschau.

PDF-Auswahl aus Files, Seitenwechsel, Zoom, auslesbarer Seitentext und gespeicherte
Seiten-/Textmarkierungen. Markierungen liegen getrennt und bleiben an der
unveränderlichen Datei-ID/Version; das Original wird nicht verändert. Leser dürfen
sie ansehen, Bearbeiter/Verwalter anlegen oder entfernen. MCP kann freigegebene
Markierungen im privaten Gerätebereich lesen (`lumen_reader_marks`).

PDF.js 6.5.438 läuft bei Bedarf im Browser-Worker. Keine PDF-Skripting-/XFA-Schicht,
keine automatisch geöffneten Links/Anhänge, keine externen Ressourcenquellen.
CMaps, Standardfonts, Farbprofile, WASM-Decoder und deren Lizenztexte werden lokal
mitgeliefert. Browser-Canvas ist auf 8 Millionen Pixel/4096 Pixel Kantenlänge
begrenzt; PDFs bis 64 MB/2.000 Seiten. Passwortdateien müssen vorerst lokal entsperrt
werden; Bildscans enthalten ohne OCR keinen auslesbaren Text. Die Markierung ist
ein gespeicherter Textauszug bzw. Seitenverweis, keine Veränderung im PDF.

Quellen: [PDF.js-Beispiel/API](https://mozilla.github.io/pdf.js/examples/),
[gepinntes Release](https://github.com/mozilla/pdf.js/releases/tag/v6.5.438),
[Lizenz](https://github.com/mozilla/pdf.js/blob/master/LICENSE).
Eigener Code steht unter AGPL-3.0-only, PDF.js und mitgelieferte Komponenten behalten
ihre ursprünglichen Bedingungen in `licenses/web/pdfjs-dist/`.

## Lumen System

App-Katalog → Gerät auswählen → Startanfrage → lokal erlauben. Als App kann
nur `system` gestartet werden; keine Dateipfade, Argumente oder Shellbefehle im
Protokoll. Kein Screenshot wird dadurch an den Server gesendet.
Lumen Companion bleibt eine Desktop-App und wird auf dem Server nicht angeboten.
Bestehende Aktionsbelege bleiben lesbar.

Lumen System kann zusätzlich Statusmessungen des ausgewählten Desktops anfragen:
CPU, RAM, Root-Laufwerk und Netzwerkraten. Hat der Nutzer `system_read` und die
lokale Systemfreigabe zuvor erteilt, misst und übermittelt der Connector diese
Werte im Hintergrund ohne zusätzlichen Dialog. Die Freigabe lässt sich lokal
und am Server widerrufen; sie erlaubt weder Prozess-/Dateiinhalte noch Fensterbilder.
Eine ausdrücklich manuell geöffnete Statusvorschau besitzt den getrennten
„Status teilen“-Weg. Einen Appstart erlaubst du weiter jedes Mal einzeln.
Die Webansicht zeigt den Messzeitpunkt. Details: [Gerätediagnose](device-diagnostics.md).
Gerätebindung, fünf Minuten Ablaufzeit, Ablehnen, atomare Übernahme und Widerruf
verwenden denselben Vertrag. Ergebnisse bleiben auf das anfragende Gerät
begrenzt. Statusabfrage und erlaubter Appstart sind getrennte Operationen.
Weitere Diagnose- und
Verwaltungsfunktionen mit eigenen Rechten stehen in
[Gerätediagnose](device-diagnostics.md) und [Geräteverwaltung](device-management.md).

## Inbox

Private IMAP-/SMTP-Konten, Posteingang mit 30 Nachrichten je Seite und Entwürfe
mit unveränderlicher Versandvorschau. Nur bewusste Browserfreigabe sendet; MCP
kann mit eigener Inbox-Gerätefähigkeit lesen und Entwürfe vorschlagen. Keine
automatischen Mails, keine IMAP-Löschung/Seen-Änderung, keine externen Bilder.
Nachrichten bis 2 MiB, explizite Anhang-Downloads und auswählbare IMAP-Ordner
mit Unicode-Namen. CalDAV findet Kalender und zeigt bis zu 90 Tage/500 Vorkommen.
Neue Termine und Änderungen einzelner Termine werden vor dem bedingten Speichern
geprüft; Serien/Einladungen bleiben im ursprünglichen Kalender bearbeitbar.
Siehe [Kalendervertrag](calendar-contract.md).
Details und Proton-Bridge-Grenze: [Inbox-Vertrag](inbox.md).

## Meeting & Radio

Gemeinsamer Einstieg mit zwei Tabs: Aufnahmen hochladen und bewusst abspielen,
auf dem Server transkribieren, ausgewählte Texte/Notizen zusammenfassen oder in
ein Hörskript umsetzen. Die lokale CPU-Erkennung verwendet whisper.cpp 1.9.4 und
das separat installierbare, hashgeprüfte Whisper-small-Modell (190 MB).
Maximal 15 Minuten/64 MB je Erkennung. Der Server liest die Aufnahme selbst und wandelt
WAV, MP3, OGG, FLAC, WebM und MP4 bei Bedarf mit FFmpeg in Mono 16 kHz um, im selben begrenzten
Offline-Prozess ohne Netzwerkzugriff; im Drive entsteht keine Kopie. Mit dem optionalen Stimmen-Modell
(WeSpeaker ResNet34-LM, CC BY 4.0, 27 MB, über dieselbe Einrichtung) steht bei mehreren Sprechern vor jeder Stelle,
wer spricht; Namen gelten nur in der Aufnahme, Stimm-Vektoren werden nicht gespeichert. Die normalen Aufträge bieten Abbruch,
Ergebnisdateien, Quoten und die Zugriffsrechte der verwendeten Quellen.
MCP benötigt die passenden Aufgaben- und Artefaktrechte.

Echte Erkennung und tatsächliche Modellantworten für Zusammenfassung/Hörskript
wurden geprüft. Browseraufnahme mit Pegel/Stoppen/Verwerfen und ausdrücklich erlaubtem Upload
ist vorhanden. Optionale lokale WAV-Vertonung und der Sprachdialog im gemeinsamen Suchfeld sind vorhanden; dafür müssen Erkennungs- und Stimmenmodelle eingerichtet sein.
Siehe [Medienvertrag](media-contract.md).

## Lesezeichen

Die eigene Startseite: Lesezeichen mit Adresse (HTTP oder HTTPS, ohne Benutzername und Kennwort), Name, Gruppe und
höchstens einem Satz mit seinem Zeitpunkt. Suche auf der Seite (Taste `/`, Eingabetaste öffnet den ersten
Treffer), Papierkorb mit Zurückholen und endgültigem Löschen (`DELETE /api/bookmarks/trash`, mit `?id=` für ein
Lesezeichen; nur die Person auf der Seite, Lumens Werkzeug nicht). Lesezeichen gehören nur der Person; es gibt kein Teilen.

Bitte an Lumen: Die Zeile neben der Suche, „Lumen: Warum?“ an einem Lesezeichen, das nicht antwortet, „Richte meine
Startseite ein“ auf der leeren Seite und „Lumen dazu fragen“ in den Details starten ein gewöhnliches Gespräch
(`POST /api/tasks` wie die Eingabe dort). Keine eigene Lauf-Art, keine eigene Werkzeugliste.

Messwerte: Ein Lesezeichen kann ein System aus Infrastruktur nennen (Formular oder `system` des Werkzeugs). Die Seite
liest dann dessen vorhandene Messwerte über `GET /api/infrastructure` mit den Rechten der Person und zeigt am
Lesezeichen höchstens drei, was über seiner Schwelle liegt zuerst. Die Seite misst nichts selbst. Wird das System
entfernt, bleibt das Lesezeichen.

Eine Adresse wird nur gefragt, solange die Seite offen ist (beim Öffnen, nach dem Speichern, bei der Rückkehr
in den Browsertab) oder wenn Lumen die Lesezeichen liest; kein Taktgeber, kein Verlauf. Es ist ein `GET` ohne
Anmeldung; ein Zertifikat wird nicht geprüft, eine Weiterleitung nur auf demselben Host verfolgt.

Das Logo eines Lesezeichens kommt vom Dienst selbst, nie von fremden Logo-Diensten: Hat ein Lesezeichen noch keines,
fragt dieselbe Prüfung nach den Bildern, die die Seite als Icon nennt (`apple-touch-icon`, `icon`; erst
Vektorbild, dann das größte, höchstens drei), sonst nach `/favicon.ico`. Nur derselbe Host, ohne Anmeldung und
Cookies, nach denselben Regeln wie die Prüfung, zusammen höchstens weitere 4 Sekunden. Behalten wird PNG, JPEG,
GIF, WebP, ICO oder SVG bis 512 KiB, wenn die Antwort sich als Bild ausgibt und der Inhalt eines ist. Eine neue
Adresse verwirft das Logo; scheitert das Holen, bleibt der Anfangsbuchstabe und die nächste Prüfung versucht es
wieder. Ausgeliefert wird es nur der angemeldeten Person (`GET /api/bookmarks/{id}/logo`, `nosniff`, gesperrte
CSP) und in der Seite nur als `<img>`.

Wen der Server fragt: beim Verwaltungskonto jede eingetragene Adresse, auch im Heimnetz. Bei allen anderen
Konten nur, wenn Schema, Host und Port ein von der Serververwaltung freigegebenes Dienstziel sind (samt
`LUMEN_SERVICE_ORIGINS`), wie bei ihren Dienstzugängen. Vom Ergebnis bleiben „antwortet“ oder „antwortet nicht“
(keine Antwort in 4 Sekunden, 502 bis 504), der Titel der Seite und der Zeitpunkt. „Nicht geprüft“ heißt, der
Server fragt dort nicht: kein freigegebenes Ziel, er selbst, Link-Local oder ein Name, den er nicht auflöst. Die
Freigabe gilt nur für diese Anfrage, nicht für Dienstzugänge, Websuche oder Rechner.

Lumen nutzt `lumen_bookmarks_read` und `lumen_bookmarks_save` in jedem Lauf nach den Rechten der Person. In
Routinen und beim Wecken schreibt es nur Sätze auf vorhandene Lesezeichen; Teilaufträge speichern nichts.

## Chat & Meet

Menschen auf demselben Server schreiben sich, im Browser, am gekoppelten iPhone und in Lumen Desktop (Geräterecht
`chat`; dort mit einer aktuellen App auch Besprechungen): Einzelchats (je Paar genau einer) und Gruppen mit Name
und einem von vier Bildzeichen. Text bis 8000 Zeichen, Antwort mit Zitat, Emoji-Reaktionen, angeheftete Chats,
die Linie „Neu ab hier“, Ungelesen-Zähler. Haken: „gesendet“ (der Server hat die Nachricht), „angekommen“ (ein offenes Lumen jeder Person, die
sie sehen konnte, hat die Chatliste geladen) und „gelesen“ (alle hatten den Chat offen). Besprechungen gibt es, wo
ein LiveKit-Server eingerichtet ist (unten). Lumen liest die Chats einer Person auf ihre Bitte („@Lumen“) und
schreibt dort erst, wenn sie genau diesen Text erlaubt; das Chatfenster eines Geräts darf genau diesen Schritt
erlauben oder ablehnen. Hält das Gerät das Recht `tasks`, zeigt das Chatfenster auch die Karte „Änderung von Lumen“
unter der Nachricht des Laufs, mit Erlauben, Nicht jetzt und Zurücknehmen (am Desktop mit dem Schlüssel der Person,
`docs/acts.md`); ohne das Recht sagt es nur, dass etwas auf ihre Erlaubnis wartet. Steht die Frage im Chat, erreicht ihr Lauf auch keine verbundenen Dienste
(Remote-MCP, Vault, Programme des Rechners) der Person; mit „Nur ich“ bleiben sie. Frage und Antwort eines solchen Laufs liest mit dem Chat nur, wer auch ihre Gespräche lesen
darf (Geräterecht `tasks`). Ein Bild öffnet sich groß im Chat, mit „Speichern“ und „Schließen“ (die Bildansicht von
Photos, `web/tests/chat-stage1.browser.js`).

Eine eigene Nachricht steht beim Senden sofort im Chat, mit Uhr („unterwegs“), danach mit Haken. Nimmt der Server sie
nicht an, stehen darunter „Erneut senden“ und „Verwerfen“; erneutes Senden speichert nichts doppelt (`client_key`). Die
eigenen Nachrichten eines Chats gehen nacheinander in der geschriebenen Reihenfolge: Eine, die nicht rausging, hält die
danach geschriebenen zurück, bis sie erneut gesendet oder verworfen ist; jede wartende lässt sich verwerfen. Ein anderes
Konto im selben Tab sieht davon nichts und wartet nicht darauf. Neues zeigt die Seite, sobald der Ereignisstrom es
meldet (Migration 287). Tempo messen, nur mit Prüfkonten: `scripts/check_chat_speed.cjs`.

Eine Datei, die noch in Drive hochgeladen wird, zeigt in ihrer Blase Balken und Prozent und darunter „Abbrechen“. Das
nimmt die Nachricht weg, lässt Drive den schon angekommenen Teil verwerfen (`DELETE /api/drive/uploads/{id}`, der
gemerkte Schlüssel zum Fortsetzen fällt mit), sendet nichts und lässt, was danach geschrieben wurde, sofort raus. Ist die
Datei ganz da, gibt es nur noch „Zurücknehmen“ an der gesendeten Nachricht. Schreibt Drive den angehaltenen Teil gerade
noch (Antwort 409), fragt Lumen bis zu sechsmal im Abstand von 0,3 s nach; ohne Antwort des Servers bleibt der Teil
liegen und dieselbe Datei macht dort weiter. Wird „Abbrechen“ in dem Augenblick gedrückt, in dem Drive die Datei schon
abschließt, bleibt sie in Drive liegen und nichts wird gesendet (`web/src/drive-upload.ts`, Probe
`web/tests/chat-upload.browser.js`).

Ohne Verbindung wird nichts abgelehnt: Die Nachricht wartet mit Uhr („Wartet auf die Verbindung und geht dann von selbst
raus.“), lässt sich so lange ändern und verwerfen und geht von selbst raus, mit demselben `client_key` also höchstens
einmal. Was noch nicht beim Server ist, bewahrt der Browser auf diesem Gerät auf, auch Datei und Sprachnachricht
(IndexedDB): Nach Neuladen oder geschlossenem Tab geht es raus, sobald Lumen im Browser wieder offen ist, gleich in
welcher App. Ein zweiter Tab nimmt einem offenen nichts weg; was ein geschlossener Tab zurückließ, übernimmt ein noch
offener erst beim nächsten Öffnen eines Chats. Von selbst geht nur raus, was unter derselben Anmeldung geschrieben wurde:
Läuft die Anmeldung ab, steht es nach erneutem Anmelden mit „Nicht gesendet.“ und „Erneut senden“ da.
„Abmelden“ löscht den Ausgang und die Entwürfe dieses Kontos auf dem Gerät (`web/src/chat-outbox.ts`, Proben
`web/tests/chat-outbox.test.ts` und `web/tests/chat-account.browser.js`). Ohne Verbindung kann der Browser die gespeicherte Chatliste und die
lokalen Kopien der Nachrichten zeigen. Für fehlende Bilder, Dateien und weitere Nachrichten braucht er die Verbindung.

Vor dem Senden bleiben Text, Verweise und Antwortbezug je Konto und Chat auf dem Gerät. Gewählte Dateien,
auch Videos, und Sprachnachrichten stehen nach Chatwechsel oder Neuladen wieder unter dem Eingabefeld.
„Entfernen“ nimmt den jeweiligen Anhang weg. Erst „Senden“ übergibt ihn an den Ausgang. Bei laufender
Sprachaufnahme stellt der Browser nach dem Neuladen die bereits gespeicherten Tonblöcke wieder her.
Das Mikrofon bleibt aus. Der letzte, noch nicht gespeicherte Teil kann fehlen.

Der Browser legt die Dateien in IndexedDB ab. Nach sieben Tagen räumt er sie beim nächsten Öffnen von Lumen auf.
Die Frist überbrückt auch ein langes Wochenende. Bis zu 64 MiB je Auswahl halten Platz für mehrere Minuten Ton
oder ein kurzes Video bereit und begrenzen den Speicherbedarf großer Anhänge. Bei größeren Auswahlen oder wenn
IndexedDB fehlt oder voll ist, bleibt das Senden aus der offenen Ansicht möglich. Die Wiederherstellung nach
Neuladen ist dann nicht gesichert (`web/tests/chat-upload.browser.js`).

„Aus Lumen“ hängt Verweise an eine Nachricht (höchstens zehn, auch ohne Text; Migration 284, `chat_links.rs`):
Dateien und Ordner aus Drive, Notizen, Projekte und ihre Aufgaben, Inbox-Aufgaben und Termine aus Lumen-Kalendern.
Termine verbundener fremder Kalender speichert Lumen nicht und lassen sich deshalb nicht verknüpfen. Gespeichert werden
nur Art und Kennung: Die Sache bleibt in ihrer App, der Verweis gibt niemandem ein Recht, und jede Person bekommt die
Karte mit ihren eigenen Rechten. Wer die Sache nicht sehen darf (oder sie gibt es nicht mehr), bekommt vom Server weder
Titel noch Art noch Kennung, nur „Inhalt, den du nicht sehen darfst“. Anhängen kann man nur, was man selbst sieht, und
nur an die eigene Nachricht. Inbox-Aufgaben gehören nur ihrer Person; andere sehen immer die gesperrte Karte. Suche:
`GET /api/chats/things?query=`. Ein Fenster von Lumen Desktop zeigt nur seine App: Dort sind die Karten Links, die die
Desktop-App im Browser öffnet; eine gesperrte (dem Rechner fehlt das Recht) führt zur Nachricht im Browser.

Der Rückweg heißt überall „In Chat & Meet“ (Drive: Datei und Ordner, Notes, Projekte und Projektaufgabe, Inbox:
Aufgabe und Termin): die Nachrichten und Gruppen, die auf die Sache zeigen, auch eine Datei, die vom Gerät gesendet
wurde, und „In Chat teilen“ (gibt es noch keinen Chat, führt dort „Neuer Chat“ hin und nimmt die Sache mit). Er zeigt nur, was die Person in ihren eigenen Chats lesen darf, und nur zu einer Sache,
die sie sehen darf (`GET /api/chats/linked?kind=&id=`). Bei Notiz, Ordner und Projekt steht er über dem Inhalt und ist
dort eine aufklappbare Zeile mit der Anzahl der Orte. In Lumen Desktop und auf dem Telefon fehlt er, weil es dort
keinen Chat gibt.

Nur wer einen Verweis geschickt hat, liest darunter, wer im Chat die Sache nicht sehen darf (je Mitglied mit dessen
eigenen Rechten geprüft, wie bei den Mitteilungen; Personen, die erst später dazukamen, zählen nicht). Bei einer
eigenen Datei oder einem eigenen Ordner gibt „Zum Lesen freigeben“ genau diesen Personen eine gewöhnliche
Lese-Freigabe in Drive; dort lässt sie sich zurücknehmen. Das geht im Browser und am Telefon mit dem Geräterecht für
eigene Drive-Freigaben (`drive_sharing`), in Lumen Desktop nie. Alles andere gibt man in seiner App frei, wo sie das kann.
Ab drei solchen Verweisen in einer Nachricht stehen diese Zeilen hinter einer, die sich aufklappen lässt.
Wer eine Gruppe verwaltet, verknüpft sie in der Gruppeninfo mit einem Projekt, das er sieht
(`PUT /api/chats/{chat}/project`). Das gibt niemandem ein Recht am Projekt; wer es nicht sehen darf, sieht die
gesperrte Karte.

„Daraus anlegen“ im Menü einer Nachricht legt mit den gewöhnlichen Wegen der Apps an: eine Aufgabe (im Projekt der
Gruppe, wenn die Person dort schreiben darf, sonst als eigene Inbox-Aufgabe), einen Termin in einem eigenen oder
bearbeitbaren Lumen-Kalender, eine Notiz, oder sie nimmt einen Anhang der Nachricht als Material ins Projekt. Die
Nachricht merkt sich, was daraus entstanden ist: Notiz und Projektaufgabe im selben Schritt wie das Anlegen
(`from_message`), sonst danach mit `POST /api/chats/{chat}/messages/{id}/made`; wer die Sache nicht sehen darf, liest
nur „Daraus wurde etwas angelegt“. Was aus der Nachricht eines anderen angelegt ist, gilt am eigenen Rechner nicht als
eigener Inhalt: Ohne Zuschauer läuft dort danach ohne Erlaubnis nichts. Chat hat keine eigenen Aufgaben oder Termine; eine angesetzte
Besprechung steht als Termin im Kalender (siehe Besprechungen), jeder andere Termin bekommt noch keinen Besprechungslink.

„Weiterleiten“ im Menü einer Nachricht legt sie als neue Nachricht der weiterleitenden Person in einen anderen ihrer Chats
(Migration 310, `POST /api/chats/{chat}/messages/{id}/forward` mit `to` und `key`; auch in denselben Chat). Gelesen wird mit der
Mitgliedschaft im Quellchat, geschrieben mit der im Zielchat: Es gibt kein neues Recht. Der Server kopiert den Text, nie die
Seite. Darüber steht „Weitergeleitet von <Person> aus „<Chat>““ (der Chat nur für eine Gruppe, die die lesende Person selbst in
der Liste hat; eigene Worte „von dir“, von Lumen geschriebene „von Lumen“); wird eine weitergeleitete Nachricht weitergeleitet,
bleibt die erste Herkunft. Ein Anhang wird eine eigene Datei im Drive der weiterleitenden Person (oben im Drive, mit
Namenszusatz, wenn der Name dort schon steht) und öffnet sich im Zielchat mit ihren Rechten, nicht mit denen der Person, von
der die Datei kam. Verweise („Aus Lumen“) gehen mit, soweit die weiterleitende Person sie selbst sieht; jede lesende Person
sieht sie mit ihren eigenen Rechten. Namen im Text („@Name“) erhalten keine Mitteilung, ein Chat mit Lumen-Lauf entsteht
nicht, und eine weitergeleitete Nachricht lässt sich nicht ändern, nur zurücknehmen. Eine Nachricht, aus der etwas angelegt
wird, gilt als fremder Inhalt, wenn die Worte weitergeleitet sind (`lumen_chat_taken`, Migration 310). Eine Nachricht geht an
einen Chat: Niemand außerhalb des Zielchats wird berührt.

Die eigene Nachricht lässt sich ohne Zeitgrenze ändern und zurücknehmen (Migration 288,
`PATCH` und `DELETE /api/chats/{chat}/messages/{id}`). „Ändern“ im Menü der Nachricht (oder die Pfeiltaste nach oben im
leeren Feld) holt den Text ins Eingabefeld; alle sehen danach „bearbeitet“, ältere Fassungen gibt es nicht. Solange
geändert wird, lässt sich nichts anhängen. Misslingt das Speichern, steht der alte Text wieder da und der neue kommt ins
Feld zurück, sobald dort nichts anderes steht. Eine
Sprachnachricht hat keinen Text zum Ändern. Eine Nachricht, die nicht rausging oder dahinter wartet, ändert man direkt
an der Blase; sie geht mit demselben `client_key`, es bleibt also auch dann bei einer, wenn der erste Versuch doch
angekommen war.
„Zurücknehmen“ fragt nach und lässt für alle nur „Nachricht zurückgenommen“ an der Stelle stehen: Text, Zitat,
Reaktionen, Erwähnungen, Anhang und mitgeschickte Verweise sind vom Chat entfernt, auch aus der Chatliste und aus den
Zitaten in Antworten. Eine mitgeschickte Datei bleibt im Drive der sendenden Person, ist über den Chat aber nicht mehr
zu öffnen. Was aus der Nachricht angelegt wurde, bleibt samt Rückweg „In Chat & Meet“ und gilt weiter als aus ihr angelegt,
und eine in Drive gegebene Lese-Freigabe bleibt bestehen. Was schon gelesen, kopiert oder heruntergeladen wurde, holt das nicht zurück. Wer eine
Gruppe verlassen hat, kann dort nichts mehr ändern oder zurücknehmen, auch nach erneutem Beitritt nicht das Frühere.

In Gruppen nennt „@Name“ eine Person: Beim Tippen von „@“ steht die Liste der Mitglieder über dem Feld (Pfeiltasten,
Enter oder Tab, Escape; antippen). Ob jemand genannt ist, liest der Server aus dem Text; es zählt der ganze Name eines
Mitglieds, das die Nachricht lesen kann. Die genannte Person bekommt eine eigene Mitteilung (wer, welche Gruppe, ohne
Wortlaut), auch bei stumm geschalteter Gruppe, und sieht in der Chatliste ein „@“. Es gibt kein „@alle“.

„Anheften“ im Menü einer Nachricht stellt sie für alle im Chat in die Zeile „Angeheftet“ über dem Verlauf (Migration
290, `POST /api/chats/{chat}/messages/{id}/pin` mit `on`). Wer im Chat ist, heftet an und löst, auch was andere
angeheftet haben. Die Zeile zeigt die zuletzt angeheftete; aufgeklappt stehen alle da, und Antippen führt zur
Nachricht, auch weit zurück. Eine zurückgenommene Nachricht verliert ihren Platz. Wer später dazukommt, sieht
Angeheftetes aus der Zeit vor seinem Beitritt nicht.

„schreibt …“: Unter dem Namen des offenen Chats steht „Anna schreibt …“ (zwei: „Anna und Ben schreiben …“, drei und
mehr: „3 Personen schreiben …“; im Einzelchat „schreibt …“), solange jemand schreibt. Die Seite meldet es mit Text im
Eingabefeld höchstens alle drei Sekunden (`POST /api/chats/{chat}/typing`) und hört es über einen eigenen Strom je
offenem Chat (`GET /api/chats/{chat}/typing`, nur solange die Seite sichtbar ist); nach sechs Sekunden ohne Meldung oder
mit der nächsten Nachricht der Person verschwindet es. Nichts davon wird gespeichert: keine Tabelle, kein Ereignis, kein
Wecken anderer Ströme; die Meldung geht im Serverprozess an die offenen Ansichten dieses Chats (ein Replikat, mehr
bräuchten PostgreSQL-Benachrichtigungen). Wer nicht im Chat ist, kann weder melden noch zuhören; ein Strom prüft alle
zehn Sekunden, ob seine Person noch im Chat ist, und endet mit `revoked`. Es gibt keinen Schalter zum Abschalten.

Datei oder Bild vom Gerät und Sprachnachrichten (Aufnahme bis fünf Minuten, WAV, etwa 1,9 MB je Minute) legt der
vorhandene Drive-Upload in das eigene Drive der sendenden Person; senden lässt sich nur eine eigene Datei. Bis zum
Senden wartet das Gewählte lokal im Entwurf des jeweiligen Chats. Wer die
Nachricht lesen darf, liest genau diese Fassung (`GET /api/chats/{chat}/messages/{id}/file`), solange sie nicht im
Papierkorb liegt; im Drive der anderen erscheint sie nicht, und eine entfernte Person verliert den Zugriff.

Je neue Nachricht entsteht für jedes andere Mitglied, das den Chat nicht stumm geschaltet hat, eine Mitteilung (eine
je Chat, die neuere ersetzt sie): Name und Gruppe, nie der Wortlaut. Wer in einer Gruppe genannt wird, bekommt
stattdessen die Mitteilung über die Erwähnung, eine eigene je Chat, die zur Nachricht führt. Beide sind erledigt,
sobald die Person den Chat liest, schreibt oder verlässt oder nach dem Ändern und Zurücknehmen nichts mehr auf sie
wartet; auch eine Erwähnung, die erst durch Ändern in schon Gelesenes kam, erledigt das Ansehen. Aufs iPhone geht sie über den vorhandenen Apple-Push nach der eigenen Wahl bei
„Chat und weitere Mitteilungen“ (Vorgabe: nur in Lumen) und mit der Ruhezeit.

Jedes aktive Konto sieht Name und Kennung der anderen aktiven Konten, keine Mailadresse (`GET /api/chats/people`).

Mitgliedschaft ist das einzige Recht (Zeilenschutz, Migrationen 282 und 283): Ein Mitglied liest den Chat und was seit seinem
Beitritt geschrieben wurde; ein Zitat von vorher bleibt leer. Wer entfernt wird oder geht, sieht nichts mehr, auch
nach erneutem Hinzufügen nicht das Frühere. Wer eine Gruppe verwaltet, ändert Name und Bild, holt und entfernt
Personen und ernennt weitere Verwalter. Geht der letzte, übernimmt das älteste Mitglied mit aktivem Konto. Alle
dürfen schreiben und gehen. Änderungen an der Gruppe stehen als Zeile im Verlauf.

Offene Seiten erfahren Änderungen über den Ereignisstrom des Kontos (`chat.changed`, nur die Chat-Kennung) und
lesen dann neu; zusätzlich alle 15 Sekunden. Gekoppelte Geräte mit dem Recht „Chat & Meet“ nutzen dieselben
Adressen und hören die Änderungen auf ihrem eigenen Ereignisstrom. Es gibt keine Ende-zu-Ende-Verschlüsselung und keine Moderation: Ändern und zurücknehmen kann nur, wer die
Nachricht geschrieben hat.

### Besprechungen

Nur wo ein selbst betriebener LiveKit-Server eingerichtet ist (`LUMEN_LIVEKIT_URL`, `_API`, `_KEY`, `_SECRET`, siehe
`rust/src/livekit.rs`); sonst zeigt Lumen nichts davon. Ton, Bild und geteilter Bildschirm laufen über LiveKit
unverändert, ohne dessen Cloud und ohne dessen Agenten; Lumen schreibt die Zugangszeichen, ruft den Raumdienst und
prüft LiveKits Meldungen. Die Adressen nehmen Browser und gekoppelte Geräte mit dem Recht „Chat & Meet“.

Eine Besprechung gehört zu einem Chat (Migration 293, `chat_meetings.rs`): „Besprechung starten“ öffnet den Vorraum,
sie entsteht erst beim Beitreten, eine je Chat zugleich; „Ansetzen“ legt eine für eine Zeit an, absagen heißt beenden.
Die anderen bekommen eine Mitteilung, außer sie haben den Chat stumm geschaltet. Beitreten darf jedes Mitglied.
Wer eingeladen hat oder die Gruppe verwaltet, beendet für alle, erneuert den Gastlink, schaltet stumm und entfernt.
Während der Besprechung ist der Chat der Gruppe ihre Seitenansicht. Sie endet durch „Für alle beenden“; eine sofort
gestartete auch durch LiveKits Meldung, dass der Raum leer ist, eine angesetzte dadurch nur, wenn ihre Zeit erreicht ist
und etwas mitgeschrieben wurde. Sonst fällt sie einen Tag nach Beginn oder angesetzter Zeit weg.

**Termin im Kalender** (`chat_meeting_dates.rs`, kein neuer Zeitgeber, keine Tabelle). „Ansetzen“ legt für jedes Mitglied des
Chats mit Konto einen gewöhnlichen Termin in den eigenen Kalender, auch für die ansetzende Person und auch bei stumm
geschaltetem Chat; für Gäste und Außenstehende nie, und eine sofort gestartete Besprechung legt keinen an. Der Termin
steht im ersten nicht ausgeblendeten Kalender, den die Person selbst angelegt hat; hat sie keinen, entsteht einer namens
„Kalender“. Er trägt den Titel der Besprechung (ohne Titel „Besprechung“), den Beginn, 30 Minuten Dauer (eine Besprechung
hat kein Ende), in der Zeitzone der Person und in ihrer Sprache, und die Erinnerung des Kalenders mit einer Minute
Vorlauf, dem kleinsten Wert, den es kennt (0 heißt dort „aus“). Sie kommt wie jede Terminerinnerung nur, wo die Person
Terminerinnerungen eingeschaltet hat (Standard: aus); ihre Einstellung ändert das nicht. In der Nutzlast steht
`_meeting` (Chat und Besprechung), und der Kalender gibt es als `meeting` aus: Im Termin führt „Besprechung öffnen“
zurück, in der Besprechungskarte des Chats führt „Termin im Kalender“ (`date` in `GET /api/meetings`) zum Termin. Die
Kennung des Termins ist aus Besprechung und Person abgeleitet; dieselbe Anfrage noch einmal legt nichts doppelt an. Sagt
jemand die Besprechung ab, bevor ihre Zeit beginnt, oder verlässt oder verliert jemand die Gruppe, kommt der Termin
dieser Person in den Papierkorb des Kalenders (dort wiederherstellbar). Eine begonnene Besprechung lässt ihren Termin
stehen. Ein Fehler im Kalender einer Person hindert die Besprechung nicht. Es gibt kein Verschieben (absagen und neu
ansetzen) und kein Ablehnen einer Einladung; wer erst später in den Chat kommt, bekommt keinen Termin.

Der Gastlink (`/gast#…`) führt ohne Konto in genau diese
Besprechung: Titel, wer einlädt, Zeit, dann Name und Vorraum. Sonst sieht ein Gast nichts aus Lumen, auch den Chat
nicht. Erneuern macht alle früheren Links wertlos. Der Link wird nicht gespeichert, sondern aus Kennung, Nummer und dem
LiveKit-Geheimnis gebildet; ein neues Geheimnis ändert alle Links.

Grenzen: Es gibt keinen Warteraum. „Entfernen“ allein sperrt nicht aus: Wer noch Mitglied ist oder den Link hat, kommt
wieder; aussperren heißt aus dem Chat nehmen oder den Link erneuern. Danach reicht das alte Zugangszeichen noch bis zu
zehn Minuten, weil ein selbst betriebenes LiveKit es nicht widerruft. Wer aus dem Chat genommen wurde, kennt den
Gastlink, bis er erneuert ist. Verschieben heißt absagen und neu ansetzen.

**Klingeln.** Eine sofort gestartete Besprechung klingelt 45 Sekunden bei den anderen („Annehmen“, „Später“), nicht in
ihrer Ruhezeit, nicht während einer erlaubten „Ruhe bis“ (außer der Chat kommt darin durch, `lumen_quiet_until`) und
nicht bei stumm geschaltetem Chat. Endet sie, ohne dass jemand angenommen, „Später“ getippt oder den Hinweis gelesen hat, bleibt seine Mitteilung als verpasst stehen (ungelesen, „… verpasst“, das Klingeln abgelaufen); die übrigen gelten als erledigt. Der Hinweis aufs iPhone trägt dann die Kategorie `lumen_ring`. Kein eigener Weg: Die Mitteilung trägt in `origin.ring` das Ende (beim Lesen dazu in `ring_left` die restlichen Sekunden nach der Uhr des Servers),
`GET /api/meetings` nennt die restlichen Sekunden, und Lesen der Mitteilung oder `POST /api/meetings/{m}/later` beendet
es überall. Die Hand heben geht über LiveKits Datenkanal (`hand`) und wird nirgends gespeichert.

**Mitschrift** (`meeting_script.rs`, Migration 350). Beim Beitritt aus. Ein Mitglied schaltet sie ein oder aus
(`POST …/script`); alle sehen es, Gäste auch. Jedes Gerät schickt nur das eigene Mikrofon, Satz für Satz
(`POST …/speech`, WAV 16 kHz, höchstens 30 Sekunden, mit dem Zeichen aus dem Beitritt). Erkannt wird auf diesem Server
mit der Spracherkennung des Diktats (ohne sie lässt sich nichts einschalten); der Ton wird nicht aufbewahrt. Die Zeilen
gehören zum Chat: `GET …/lines` und `lumen_chat_read` lesen sie, mit denselben Rechten wie Nachrichten.
**Nachlesen** (Web, `chat-script-view.tsx`): Die Nebenansicht „Mitschrift“ liest `GET …/lines` für Mitglieder des Chats ab
ihrem Beitritt, laufend oder beendet (kein Ablauf, keine Größengrenze, kein Blättern); Gäste lesen sie nie. Sie öffnet sich
an der Notiz „Besprechung beendet“, in der Leiste einer laufenden Besprechung und über jede Zeit `[mm:ss]` des Protokolls
(Sekunden seit der ersten gesprochenen Zeile; ohne Zeile in drei Sekunden Nähe sagt sie das und markiert keine).

**Protokoll.** Kein eigener Lauf: Wer die Mitschrift einschaltet, während dafür in diesem Chat noch kein Auftrag wartet, bekommt aus der Seite eine gewöhnliche, einmalige
Routine auf `meeting.ended` in diesem Chat (unter Routinen änderbar und löschbar; braucht „Aufgaben“, ein Gerät ohne
das Recht sagt, dass es nicht ging). Sie startet eine Minute nach dem Ende, für die letzten Sätze, und nur, wenn etwas mitgeschrieben wurde. Am Ende steht im Chat die Notiz „Besprechung beendet“; lief keine Mitschrift, sagt
sie das und nichts startet. Der Text der Routine ist ein Satz, der die Anleitung `lumen-chat` nennt („Schreib das Protokoll der
Besprechung in den Chat (Anleitung lumen-chat).“); wie das Protokoll aussieht (Entschieden, Offen, Aufgaben je Name,
Zeiten [mm:ss]), wie Lumen die Zeilen liest und dass es als Antwort auf die Notiz geschrieben wird, steht in dieser
Anleitung (`server/skills/lumen-chat/SKILL.md`), nicht im Seitencode. Sie steht auch bereit, wenn jemand das Protokoll von
Hand verlangt. Bereits angelegte Routinen behalten ihren früheren Text. Lumen schreibt mit
`lumen_chat_write` erst nach dem Erlauben. Seine
Antwort auf die Notiz zeigt der Chat als Protokollkarte mit „Meine Aufgaben anlegen“; Menschen antworten nicht auf die
Notiz. „Was hab ich verpasst?“ in der Besprechung fragt Lumen im Seitenfenster, nur für die fragende Person.

## Haushalt

Verträge, Geräte und eigene Ereignisse mit Anbieter, Referenz, Beginn, Frist,
Notizen und bis zu 20 bewusst ausgewählten Belegen. Belege verweisen auf feste
Dateiversionen. Persönliche und freigegebene Einträge behalten ihre
Zugriffsrechte; Leser können ansehen, Bearbeiter ändern. Revisionskonflikte überschreiben keine Entwürfe.
Archivieren behält Daten/Belege; das Archiv kann nachgeladen werden.

„Erinnerung einrichten“ öffnet die vorhandenen Routinen mit dem Fristencheck als
Vorauswahl. Erst ausdrücklich aktivieren: Zeitzone, Vorlauf und die Ruhezeit gelten.
Welche Fristen ihren Vorlauf offen haben, rechnet der Server (`lumen_news_since`, Bereich
Haushalt); ob und was gemeldet wird, entscheidet der Lauf mit `lumen_notification_send`,
nachdem er gesehen hat, was frühere Läufe meldeten. Keine automatische Kündigung,
Zahlung oder Nachricht. MCP benötigt die neue, standardmäßig ausgeschaltete
Haushalt-Fähigkeit; Dateiverknüpfungen zusätzlich Artefaktrecht.
Siehe [Haushaltsvertrag](household-contract.md).

Meeting & Radio bietet außerdem optionale lokale WAV-Vertonung ausgewählter
Texte, mit separatem Modelldownload und 8-GB-RAM-Voraussetzung.
Siehe [Stimmenvertrag](voice-contract.md).
