# Lumen Audio Studio: gebundene Desktop-App

Dieser Vertrag beschreibt die implementierten Servergrenzen der Audio-App
und die getrennten Nachweise vom **21.10.2026**. Aktuelle Desktop-Starter öffnen
diese gemeinsame Server-App. Die Aussage „noch kein Installationsbeleg“ unten
gehört zum damaligen Prüfstand und ersetzt keinen späteren Releasebeleg.
Mikrofonhardware und konkrete Modellinferenz müssen weiterhin gesondert geprüft werden.

## Quellvertrag und Abnahme vom 21.10.2026

Quellstand 21.10.2026. Noch kein Installations- oder Produktionsbeleg.

- Die eigene App-Anmeldung heißt `audio`, nutzt `media` und öffnet `?app=media&presentation=desktop`.
  Sie gibt keine allgemeinen Files-/Tasks-, Verwaltungs- oder anderen App-Routen frei.
- Aufnehmen/Dateiauswahl verwenden dieselbe Server-Media-Ansicht. Native Mikrofonberechtigung
  und Dateiauswahl gehören zum getrennt geprüften Host. Kein Modell wird automatisch installiert.
- Der rohe Upload unter `/api/media/recordings` bleibt bei 64 MiB, verwendet den vorhandenen
  globalen Uploadslot, das schon konfigurierte separate Processingvolume (`LUMEN_COMPOSE_SCRATCH`)
  und Files-Publikationsjournal. Kein Systemdisk-Fallback. Die Cookie-/Gerätefreigabe wird
  vor und nach den tatsächlichen Schreibschritten geprüft. IDs dienen dem begrenzten Replay.
- Aufnahme-Metadaten und Range-Inhalte werden nur über typisierte Media-Routen gelesen.
  Tatsächliche Drive-/Photos-/Artifact-Freigaben gelten weiterhin.
- Audio-Aufträge laufen über vorhandene Producer/Worker. Ihre unveränderlichen Receipts
  binden Originalgerät, Freigaberevision, Eingaben und Aufnahmeversion. Sie dürfen nach
  Schließen/Abmelden weiterlaufen; widerrufene oder geänderte Rechte verhindern Verarbeitung
  und Veröffentlichung. Ausgewählte Live-Quellen behalten Freigabe- und Versionsprüfungen.
- Ergebnisse/Abbruch erscheinen im bestehenden Detaildialog innerhalb Audio Studio.
  Die normale Browser-Navigation bleibt erhalten. Abgelaufene einzelne Quellen machen
  nicht die gesamte eingebettete Aufgabenliste unbenutzbar.
- `lumen_media_transcribe` und `lumen_media_speak` nutzen dieselben
  Producer und Grants. Der normale `lumen-audio`-Skill ist discoverable; Lernskills bleiben
  unverändert. Die Tools starten weder Mikrofon noch Wiedergabe und warten nicht auf ein
  weiteres Modell, während sie selbst den Worker belegen.
- Native Entwurfs-Hooks akzeptieren ausschließlich gebundene Text-/Kontextdaten und
  Aufnahme-UUIDs, niemals lokale Pfade, URLs oder Tokens. Sie starten keine Verarbeitung.
  Aktive Aufnahmen, abgelehnte Übernahme und neuere Eingaben bleiben erhalten.

Gezielte Gegenprüfung: echte PostgreSQL-/Storage-/Worker-/HTTP-MCP-Tests mit synthetischen
Konten und zwei Dateisystemen; bestehende Desktop-Session-/Mobile-Audio-Verträge; Browserweg
mit gemockten API-Antworten für Upload, Vorbereitung, Ergebnis/Polling und Entwurfserhalt.
Vier Themes und schmale Ansicht verwenden die bestehenden Panorama-Abstände/Bausteine.
Keine Aussage über echte Inferenz, Hardware-Mikrofon oder installierten nativen Host.

Audio-Inhalte werden unter `/api/media/records` pro Konto gespeichert. Die API liefert
stabile IDs, exaktes Create-Replay, Revision-CAS, Papierkorb und Wiederherstellen; Speichern
startet keinen LLM-Auftrag. Titel/Revision und Payload-Pointer sind kleine SQL-Metadaten,
Text und ContextRefs liegen als geprüfte unveränderliche JSON-Fassung auf dem eingerichteten,
budgetierten `app_data`-Store. Ein fehlender/voller Store wird nicht lokal ersetzt.

`GET /api/media/sources/{id}?kind=note|file|conversation` liefert für eine explizit ausgewählte
Identität nur aktuelle grantgeprüfte ContextRef-Metadaten. Der Native Host kann damit einen
bekannten Note-ID auf dessen tatsächliche Revision auflösen. Keine allgemeine Documents-Route
oder implizite Inhaltsfreigabe wird geöffnet. Quellen-Titel in einem gespeicherten Entwurf
sind Metadaten; bei tatsächlicher Skripterstellung gelten die aktuellen Source-/AI-Freigaben.

Der Web-Editor kann gespeicherte Inhalte laden, ändern, wieder öffnen und aus dem Papierkorb
wiederherstellen. `?app=media&record=UUID` und die gebundene Native-Referenz `app=media`
öffnen denselben Inhalt. Der getrennte Native-Capture-Schnitt muss diese persistente API
verwenden; ein bloßer JS-Entwurf ersetzt keinen gespeicherten Agenda-/Radio-Bestand.

Grenze: für diese Audio-Devicewege gelten `media` und `tasks`; byte-/quellbezogene Rechte
kommen konkret hinzu. Task-Opt-out wird nicht durch eine geliehene Browseridentität umgangen.
Die Native-Host-Capture-/Dateiauswahl-/Mikrofon-Abnahme ist ein getrennter Installationsbeleg.

## Bibliothek & Studio (21.10.2026)

Audio Studio verwendet eine gemeinsame Bibliothek links und einen Editor rechts. Die
Tabs Text/Skript, Ergebnis und Quellen ersetzen die gleichzeitig offenen
Formularblöcke. Aufnahme und Verarbeitung öffnen eigene Dialoge. Vorhandene
Aufnahmen, gespeicherte Inhalte, Revisionen, Papierkorb und Native-Hooks bleiben
beim selben Server-Vertrag; es gibt keine zweite Desktop-Implementierung.

Der Player zeigt eine echte, optional aus der gewählten Aufnahme berechnete Wellenform,
Position und Geschwindigkeit. Die Analyse bleibt auf 15 Minuten/32 MiB begrenzt und
blockiert keine Wiedergabe. Kein vorgetäuschtes Signal bei nicht dekodierbaren Dateien.
Ergebnisse bleiben im Editor; laufende Aufträge werden dort abgefragt. Übernehmen eines
Ergebnisses ersetzt vorhandenen Text nur nach Bestätigung. Speichern startet keine KI.

`GET /api/media/processing` liefert für das berechtigte Konto die lokalen ASR-Daten
und die nutzbaren Textmodelle ohne Schlüssel. Anbieterermittlung erfolgt erst beim
Öffnen des Dialogs und blockiert die Bibliothek nicht. Die Modellwahl gilt für neue
Textaufträge dieser Sitzung und wird tatsächlich an den vorhandenen Producer übergeben.
Der zusätzliche freie Nachbearbeitungsauftrag geht direkt an das LLM; keine Wortfilter
oder anwendungsspezifische Interpretation. Modell/Prompt sind Teil des unveränderlichen
Auftragsvertrags. Bestehende Null-Modell-Verträge behalten ihre Prüfsumme.

Spracherkennung ist weiterhin lokal (whisper.cpp), Textaufbereitung verwendet die
gewählte bestehende KI-Anbindung. Deren Inferenzort wird nicht aus dem Namen geraten.
Cloud-ASR ist nicht implementiert und wird im Dialog ausdrücklich so bezeichnet.
Aufnahmen aus Mobile/Drive erscheinen über die bestehende persönliche Medienbibliothek;
ein nativer iPhone-Mikrofonrecorder oder ein neuer iOS-Build ist nicht Teil dieser Web-Änderung.

Verifikation: PostgreSQL/ACL-/Contract-Tests sowie Browserregression mit synthetischen
API-Antworten für Player/Wellenform, Textmodell und Auftrag, Blankzeilen/Persistenz,
verspätete Native-Imports, Papierkorb und Wiederherstellen. Vergleich in vier Themes
bei 390/1440 Pixeln. Keine Behauptung einer echten Inferenz- oder Hardware-Mikrofonabnahme.

## Gemeinsame App-Sitzung erneuern

`POST /bridge/apps/session-renew` benötigt die bestehende native
Geräteauthentifizierung sowie `app` und den SHA256-Hash der bestehenden
App-Sitzung. Es verlängert nur diese vorhandene Sitzung um 15 Minuten,
auch nach rein zeitlichem Ablauf. Konto, Desktop-Gerät, Ursprung, App,
aktuelle Gerätefreigabe und deren Revision müssen übereinstimmen. Nach
Abmeldung oder Rotation ist der alte Nachweis gelöscht und nicht erneuerbar.
Cookie und CSRF werden nicht gewechselt; laufende Editoren und bestehende
Auftragsnachweise bleiben gebunden. Kein Geräte-Bearer gelangt an die Webseite,
kein Fachauftrag wird wiederholt. Der gemeinsame native Host erneuert eine
Minute vor Ablauf und verwendet denselben Weg bei „Erneut prüfen“.

## Text mit laufender Marke (24.11.2026)

Erste Runde nach dem freigegebenen Klick-Entwurf `lumen-audio-studio-entwurf.html`. Quellstand,
noch nicht installiert. In der Oberfläche heißt das Ergebnis der Spracherkennung **Text**, ein
Absatz mit Zeitmarke **Stelle**; `lumen_media_transcribe` und der Auftragstyp `transcription`
behalten ihre technischen Namen.

- Ein Klick auf eine Stelle spielt sie ab; der Zeit-Knopf bleibt der Weg per Tastatur. Markierter
  Text startet nichts.
- Die laufende Marke folgt der Wiedergabe. Der Beginn jeder Stelle stammt aus der Zeitmarke; innerhalb
  einer Stelle rückt die Marke gleichmäßig vor, weil es keine Zeiten je Wort gibt.
- „Korrigieren“ öffnet jede Stelle als eigenes Feld. Zeitmarken, andere Stellen und Leerzeilen
  bleiben unverändert; eine eingetippte Zeitmarke wird entfernt. Text ohne Zeitmarken und der
  Quelltext eines Hörstücks behalten das eine große Feld.
- Prüfung: `web/tests/desktop-audio.browser.js` (Klick, Marke, Korrektur, altes Wort). Ansehen ohne
  Anmeldung: `web/tests/audio-studio.html` mit erfundenen Daten und Tönen statt Sprache.

## Aufnahme-Ansicht ohne Reiter (24.11.2026)

Zweite Runde nach dem Klick-Entwurf, nur Web. Quellstand, noch nicht installiert.

- Bibliothek: „Aufnehmen“ und „Hochladen“ stehen über der Liste. Eine Aufnahme ist eine Zeile:
  „Aufnahme mit Text“, „Nur Ton, noch kein Text“ oder „Wird zu Text …“. Seit Runde 3 liest der
  Auftrag die Aufnahme selbst (`media_file` ist die Aufnahme); die Seite findet ihn darüber.
- Aufnahme: Titel direkt änderbar, Player in einer Zeile und beim Scrollen oben, darunter der Text.
  Die Reiter Text/Ergebnis/Quellen gibt es nur noch bei „Hörstücke & Radio“. Unter 700 px wechseln
  Liste und Aufnahme einander ab („Zur Liste“).
- Vom Ton zum Text: „Lumen nimmt auf“ → „Speichern und zu Text machen“ / „Nur speichern“ /
  „Verwerfen“ → „Ton gespeichert“, „Wird zu Text“ (mit dem Stand des Auftrags), „Fertig“. Der fertige
  Text wird als Text der Aufnahme gespeichert. Ein Text ohne Zeitmarken oder über 18 000 Zeichen wird
  nicht von allein übernommen.
- Die Liste `GET /api/media/records` nennt nur Titel, Art, Revision und Papierkorb, nicht die Aufnahme eines Textes.
  Die Seite liest deshalb jeden gespeicherten Text einmal je Revision und zeigt Aufnahme und Text als eine Zeile
  (gefunden im echten Lauf auf Staging am 24.11.2026; die Testantworten verhalten sich seither wie der Server).
  Offen: die Aufnahme als Spalte von `audio_records`, dann entfällt das einzelne Lesen.
- Prüfung: `web/tests/desktop-audio.browser.js`; ansehen ohne Anmeldung: `web/tests/audio-studio.html`.

## Notiz, Projekt, Spracherkennung ohne Kopie (30.11.2026, Runde 3)

- „Zu Text machen“ übergibt die Aufnahme selbst. Der Auftrag kopiert sie geprüft in seinen privaten
  Arbeitsordner; Mono-WAV mit 16 kHz und 16 Bit nimmt die Erkennung direkt, alles andere (WAV, MP3, OGG,
  FLAC, WebM, MP4 bis 64 MB) wandelt FFmpeg hinter `isolate` um (offline, nur dieser Ordner, nach
  901 Sekunden abgeschnitten, damit eine zu lange Aufnahme erkennbar bleibt). Der Ordner verschwindet
  mit dem Lauf. Früher legte die Seite eine Kopie `… – Spracherkennung <id>.wav` im Drive ab; solche
  vorhandenen Kopien bleiben unverändert dort und erscheinen jetzt als eigene Aufnahme.
- „Notiz anlegen“ (`POST /api/media/records/{id}/note`, Revision, `request_id`, optional `summary`,
  `marks`, `collection`): eine neue Notiz in Notes mit dem ganzen Text oder mit Lumens Zusammenfassung
  (die Seite bietet dafür das Ergebnis aus „Zusammenfassen“ an: Zusammenfassung, Beschlüsse, offene Punkte als
  Aufgabenliste; der Server nimmt jeden Text des Studios und fragt nicht, welcher Knopf ihn bestellt hat). Die erste
  Zeile verweist auf die Aufnahme (`?app=media&record=<id>`); Zeitmarken werden auf Wunsch Links zur
  Stelle (`&t=<Sekunden>`), sonst entfallen sie. „Link öffnen“ in Notes folgt dem Verweis. Nur im Browser
  oder auf Mobile mit Notes-Recht, nicht in der eigenen Desktop-App-Sitzung des Audio Studios.
- „Zum Projekt“ ordnet die Tondatei über den vorhandenen Weg der Projektquellen zu
  (`POST`/`DELETE /api/project-collections/{id}/links`, Art `file`); die Notiz kann im Dialog Material
  desselben Wegs werden (Art `note`). `GET /api/media/records/{id}/links` nennt die Notizen, die auf die
  Aufnahme verweisen, und die Projekte mit ihrer Tondatei, soweit die Person sie sehen darf (RLS).
- Stimmen: siehe Runde 4.

## Stimmen (30.11.2026, Runde 4)

- Nach der Erkennung unterscheidet `lumen-backend speakers` (Kind hinter `isolate`: liest nur den Arbeitsordner,
  das Modell und die ONNX-Runtime des Abbilds, 2 Threads, 2 GiB, höchstens 600 s) die Sprecher je Stelle: Kaldi-
  Merkmale wie bei WeSpeaker, Stimm-Vektor aus `voxceleb_resnet34_LM.onnx` (WeSpeaker ResNet34-LM, CC BY 4.0, 26,5 MB,
  `server/media_models.json`), Gruppierung je Aufnahme (Average-Linkage, Kosinus ≥ 0,5, höchstens 9 Stimmen).
  Stellen unter 1 s übernehmen die Stimme davor; von langen Stellen zählen die mittleren 10 s.
- Mit mindestens zwei Stimmen steht im Text `[mm:ss] **Stimme N:** …` (N nach erstem Auftreten). Eine Stimme allein
  (Diktat) bleibt ohne Namen. Die Vektoren gibt es nur im Kindprozess; gespeichert wird nur der Text.
- „Stimmen“ über dem Text: Probe (längste Stelle), „Namen geben“ ersetzt den Namen in allen Stellen und speichert
  die Aufnahme; derselbe Name für zwei Stimmen legt sie zusammen; beim Korrigieren lässt sich eine Stelle einer
  anderen Stimme geben. Kein Stimmabdruck, kein Wiedererkennen über Aufnahmen hinweg.
- Einrichtung: `POST /api/speech/setup` lädt neben dem Sprachmodell das Stimmen-Modell (fester Commit, Größe,
  SHA-256); eine ältere Einrichtung holt nur dieses nach. `GET /api/speech/status` und `/api/media/processing`
  nennen `speakers`. Ohne Modell bleibt der Text ohne Stimmen; scheitert die Unterscheidung, ebenso (Serverlog
  `speakers.failed`).

## Zusammenfassung und Hörskript sind gewöhnliche Aufträge (08.12.2026)

Ersetzt, was oben für Skripte eine eigene Auftragsart voraussetzt. Quellstand.

- `POST /api/media/script` (Anfrage unverändert) legt einen Auftrag der Art `assistant` an. Sein Auftragstext
  kommt aus `server/audio_orders.json` je `mode` (je Name nur `text`; der Server fragt nirgends, welcher es ist); Lauf, Werkzeuge, Rechte, Gedächtnis, Lernen und das Gespräch
  sind die jedes Auftrags. `tasks.engine_trace.audio` (`meeting`/`radio`) sagt nur, dass das Audio Studio ihn
  angelegt hat: Der Lauf liest es nicht.
- Auch die eigene App-Sitzung `audio` legt so einen Auftrag an. Er trägt ihr Gerät: Seine Werkzeuge gelten nach
  den Freigaben dieses Geräts (Aufgaben plus je Werkzeug dessen Bereich), nicht nur nach „Medien“; mit dem
  Schlüssel der Person geöffnet, gilt er als von ihr begleitet. Die Sitzung liest Auftrag, Ergebnis, Verlauf und
  Werkzeugschritte jedes Auftrags aus dem Studio (auch aus Browser und Mobile gestarteter; nicht der
  Fortsetzungen) und kann ihn abbrechen, aber nichts erlauben. Die Bindung an Freigaberevision und Eingaben
  (`audio_desktop_tasks`) haben nur Spracherkennung und Vertonung.
- Vom Text des Auftrags gelten für die Leitplanke Abfluss nur die Worte aus „Mit Lumen nacharbeiten“ als die
  der Person; ein übergebener Text zählt wie ein Anhang als fremder Inhalt.
- Ein Skript-Werkzeug gibt es nicht mehr: Im Gespräch schreibt Lumen Zusammenfassung oder Skript selbst.
- `radio_script` und `meeting_summary` sind Aufträge früherer Versionen: lesbar, nichts legt sie an. Sind sie
  beendet oder angehalten, meldet ihre Zeile `can_control: false`, sodass keine Oberfläche „Erneut ausführen“
  anbietet.
