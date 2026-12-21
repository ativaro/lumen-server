# Kalender in Lumen Inbox

## Native private und gemeinsame Kalender

Lumen-Kalender haben eigene Termine und ausdrückliche Freigaben pro Kalender.
Nur angemeldete Lumen-Nutzer desselben Servers können eingeladen werden.
„Ansehen“ erlaubt Lesen; „Bearbeiten“ zusätzlich Terminänderungen. Erst die
Annahme macht Termine sichtbar. Nur der Eigentümer verwaltet Freigaben;
Widerruf, Verlassen und Ausblenden werden bei neuen Zugriffen unmittelbar geprüft.
Andere Projekt- oder Gerätefreigaben werden dadurch nicht erteilt.

Tag, Woche, Monat und Agenda verwenden dieselben Panorama-Bausteine. Kalenderwahl,
Farben und Ansicht werden persönlich gespeichert. Termine unterstützen IANA-
Zeitzonen, ganztägige/mehrtägige Einträge sowie tägliche, wöchentliche, monatliche
und jährliche Serien. Einzelnes Vorkommen, folgende Termine und gesamte Serie
haben ausdrückliche Bearbeitungswege und revisionierte Rücknahme. Native
Löschungen gehen in einen wiederherstellbaren Papierkorb.

Erinnerungen erlauben1–43200 Minuten Vorlauf,0 bedeutet aus. Vorhandene Lumen-
Mitteilungen, die Ruhezeit und das persönliche Push-Opt-in bleiben maßgeblich.
Geänderte/gelöschte Termine und entzogene Rechte lösen keine alten Hinweise aus.
Historische Meldungen werden dafür nicht umgeschrieben.

Eine für eine Zeit angesetzte Chat-Besprechung legt für jedes Chat-Mitglied einen Termin in den eigenen Kalender
(`_meeting` in der Nutzlast, ausgegeben als `meeting`, Erinnerung eine Minute vorher; siehe Besprechungen in `apps.md`).
Er ist ein gewöhnlicher Termin und lässt sich ändern und löschen; die Absage der Besprechung nimmt ihn in den Papierkorb.

Teilnehmende allein versenden nichts. ICS-Vorschau und Einladungsentwürfe nutzen
vorhandene Kontakte/Inbox und erhalten Original-UID, Organisator und Sequenz.
Gesendet wird ausschließlich nach eigener Freigabe der konkreten Nachricht;
Terminrevision und Rechte werden unmittelbar vor Versand erneut geprüft.
Einfacher Einzel-/Serienimport unterstützt1900–2099; komplexe ICS-Ausnahmen
bleiben Original und werden nicht verlustreich konvertiert.

Ein übernommener Mailtext ist eine Kopie und in einem geteilten Kalender sichtbar.
Der private Originalmail-Verweis bleibt beim Ersteller. Ein Notes-/Projektlink
zum Kalender verleiht anderen keine Kalenderrechte. Gespräche und Rückverweise
unterscheiden die gesamte Serie vom ursprünglichen occurrence_key eines Vorkommens.
Kalender-Suche und freie Zeiten lesen die vollständig ausgewählten, aktuell
berechtigten Kalender; unzugängliche/fehlende Daten sind keine freie Zeit.

## Verbundene Kalender

Google und Microsoft verwenden den vorhandenen OAuth-Ablauf mit eigener
Kalenderfreigabe und getrennten verschlüsselten Tokens. Eine Mailfreigabe genügt
nicht. Einrichtung unter Konten → Kalender verbinden; eine passende serverseitige
OAuth-Registrierung und freigeschaltete Provider-API sind Voraussetzung.
Zusätzliche Freigaben bestätigt der Nutzer selbst. Native, Google-, Microsoft-
und CalDAV-Kalender erscheinen anschließend in derselben Übersicht.

Anbieterrollen, aktueller Kontostand und beobachtete ETags begrenzen Änderungen.
Nichtserie/nichteingeladener Termin: unveränderlicher Vorher-/Nachher-Vorschlag,
persönliche Prüfung, anschließende bedingte Speicherung. Unveränderte Inhalte und
unbekannte Originalfelder bleiben beim Anbieter erhalten. Konflikte und unklare
Antworten werden nicht blind wiederholt. Anbieter-Serien, Einladungen und nicht
wiederherstellbare Löschungen bleiben im ursprünglichen Kalender; die Oberfläche
bietet dafür keine falsche Schreibaktion.

### CalDAV-Verbindung

Umfang: privates Konto, vorhandene Kalender finden, begrenzte Zeitspanne anzeigen,
neue Termine und ausdrücklich geprüfte Änderungen einzelner Termine. Derselbe
private Inbox-Gerätescope für lesende MCP-Werkzeuge und Änderungsvorschläge.
Keine automatische Änderung oder Aufnahme ins Gedächtnis.

- HTTPS mit freigegebenem Host/Port, fest aufgelöster IP und gültigem Zertifikat.
  Zugangsdaten im vorhandenen separaten Dienstschlüssel, gebunden an Konto/Besitzer.
  Keine Redirects, fremden Origins, Klartext-/TLS-Bypässe, unbeschränkten XML-Antworten.
- URL, Benutzer und App-Passwort; vorhandene Kalender auswählen. Die bestehende
  Mailziel-Verwaltung erhält CalDAV, kein weiteres Administrator-Rechtesystem.
- Kalendererkennung über current-user-principal/calendar-home-set und PROPFIND.
  REPORT mit Zeitgrenze und serverseitiger Serienexpansion; maximal 90 Tage und
  500 Vorkommen. HTML/Inhalte bleiben Text, externe Ressourcen werden nicht geladen.
- Änderungen als unveränderlicher Vorschlag im privaten Konto; explizite Browser-
  Bestätigung. PUT mit If-Match, Neuanlage mit If-None-Match. Unklarer Sendestand
  wird niemals automatisch wiederholt. Fremde URLs und Ressourcen abweisen.
- Desktop-Regel übernehmen: vorhandene Serien und Einladungen im ursprünglichen
  Kalender bearbeiten; eine Einzeländerung darf keine Wiederholungsregeln,
  Alarmdaten oder unbekannten Originalfelder stillschweigend verwerfen.
- Keine eigenen Wiederholungs-/Zeitzonenparser: icalendar für ICS; CalDAV-Server
  expandiert Serien. Begrenzte DAV-Anfragen über vorhandene HTTPS-Grenzen,
  defusedxml für XML. Pakete exakt pinnen, Hashes/Lizenzen/SBOM aktualisieren.

Abnahmewege: echter TLS-DAV-Testserver (Entdeckung, Anzeige, Schreibbedingung, Konflikt),
fremder Nutzer/Admin, Widerruf, URL-/XML-Angriffe, Unicode/Zeitzonen/Serien,
Parallelfreigabe/Abbruch, DE/EN und mobile Browserbedienung.

Referenzen: [CalDAV RFC 4791](https://www.rfc-editor.org/rfc/rfc4791.html),
[Principal discovery RFC 5397](https://www.rfc-editor.org/rfc/rfc5397.html),
[icalendar BSD-2-Clause](https://github.com/collective/icalendar/blob/v7.3.0/LICENSE.rst).

## Persönliche Darstellung

`GET/PATCH /api/inbox/preferences/calendar` speichert Ansicht, sichtbare Kalender-IDs und semantische Farbauswahl privat im bestehenden Inbox-Einstellungsdatensatz. `visible:null` bedeutet automatische Erstauswahl, `[]` bewusst keine Kalender. PATCH verändert nur übergebene Felder; Farben werden einzeln zusammengeführt, `null` entfernt einen Farbwunsch. Gespeicherte IDs verleihen keine Rechte; Lesen/Ändern prüft weiterhin aktuelle Kalenderfreigaben. Die Route gehört zum gemeinsamen Inbox-Vertrag für Browser, Desktop und Mobile.

Tag/Woche/Monat/Agenda nutzen dieselben Termine und Datumshelfer. Ganztägige Enddaten bleiben exklusiv; Vorkommen erhalten auf der Oberfläche Identität aus Kalender, Termin-ID und Start. Zeitraster verwenden lokale Anzeige mit sichtbarer Zeitzone, lösen Überschneidungen über Spalten und zeigen dichte Gruppen vollständig aufklappbar. Auf kleinen Breiten bleibt die Wochenauswahl erhalten, das Raster zeigt einen Tag.

Terminbearbeitung verwendet Compare-and-swap. Eine exakte identische PUT-Wiederholung wird ausschließlich bei genau der unmittelbar folgenden Revision bestätigt; weitere oder abweichende Änderungen ergeben409. Rücknahme ist ebenfalls revisioniert und überschreibt keine zwischenzeitliche Änderung. Raster und Formular nutzen denselben Speicherweg; eigene ungespeicherte Texte bleiben bei Fehlern im Editor. Serientermine werden bis zur ausdrücklichen Wahl des Serienumfangs nicht per Drag-and-drop geändert.

## Strukturierte Serien

`repeat` unterstützt none/daily/weekly/monthly/yearly. `recurrence` enthält interval1–366, wöchentliche weekdays0–6 (Montag0), count1–10000 oder ein inklusives until-Datum. Installiertes dateutil erzeugt die Regeln; nicht vorhandene lokale Uhrzeiten werden vor der COUNT-Zählung ausgeschlossen. Monatsenden/Schalttage bleiben Kalenderregeln. Die Ausgabe trägt occurrence_key (ursprünglicher Zeitpunkt in UTC oder Ganztagsdatum), series_sequence und ggf. series_remaining. Mehrfache Ortszeiten verwenden das erste Vorkommen, unverändert gelesene Zeitpunkte behalten ihren tatsächlichen Offset.

Das explizite Eingabemerkmal `local_time:true` erlaubt dem gemeinsamen Editor Ortszeiten ohne Offset in der angegebenen IANA-Zeitzone; es wird nicht gespeichert. Ungültige Ortszeiten werden abgewiesen. Ohne das Merkmal gilt weiterhin Offsetpflicht. `timezone` im Terminabruf bestimmt die Anzeigegrenzen. Antworten paginieren an vollständigen Serieneinträgen, maximal1000 Vorkommen und4MiB pro Seite; passt eine einzelne Serie nicht hinein, muss der Zeitraum kleiner werden.

Regelquelle: [dateutil RRULE](https://dateutil.readthedocs.io/en/stable/rrule.html), [RFC5545](https://www.rfc-editor.org/rfc/rfc5545).

## Serienausnahmen und Rücknahme

`PATCH /api/calendar/local/{calendar}/events/{event}/occurrence`: operation_id, revision, ursprüngliches occurrence (UTC-Zeitpunkt oder Ganztagsdatum), scope one/following, action save/cancel/reset und bei save vollständiges EventBody. Einzelne Vorkommen erhalten keine eigene Wiederholung. Folgeserien brauchen eine neue Event-ID; der gemeinsame Editor übernimmt series_remaining. Regeländerungen der gesamten Serie nutzen weiterhin PUT.

Ausnahmen liegen begrenzt im vorhandenen Event-Payload; Bibliotheksregeln bleiben maßgeblich. Beim Aufteilen/Regeländern werden sie nach ihrer ursprünglichen Serienposition zugeordnet und behalten ihren ausdrücklich geänderten Inhalt/Zeitpunkt. Kann die neue Regel eine Ausnahme nicht vollständig aufnehmen,409 ohne Änderungen. Abgesagte einzelne Ausnahmen behalten gespeicherten Inhalt; abgesagte Folgeserien werden als eigene trashed-Datensätze erhalten. Die ursprüngliche Serie und deren private Quelle bleiben bestehen; ein anderer Ersteller übernimmt keine private Mail-ID. series_parent verweist auf die gemeinsame Ursprungsserie.

`POST .../events/{event}/undo` mit operation_id/revision nimmt nur die eigene letzte Änderung zurück, prüft bei Aufteilungen beide Revisionen und verändert beide Teile in derselben Transaktion. Exakte Wiederholung derselben Änderung/Rücknahme ist idempotent. Folgeserien werden bei Rücknahme wiederherstellbar ausgeblendet. Interne, auf die letzte Rücknahme begrenzte Quittungen werden nie ausgegeben und nicht rekursiv ineinander kopiert. Browser, native Inbox-Sitzungen, Mobile und Kalenderlesewerkzeuge behalten denselben Vertrag.

## Cache und Hintergrundabgleich

Metadaten/aktive Zeiträume werden über vorhandene Worker abgeglichen, auch ohne
offenen Browser. Private externe Kopien sind verschlüsselt und an Nutzer, Konto,
Revision, Zeitraum und Zeitzone gebunden, begrenzt auf12 Zeiträume/32MiB pro Nutzer.
Bekannte Konto-/Abruffehler verhindern Ausgabe als aktueller Stand. Die Oberfläche
kennzeichnet den Anbieterstand. Frische Freizeitenprüfung liest die Quelle erneut.

Der flüchtige UI-Cache gilt nur für den angemeldeten Nutzer, maximal12 Bereiche/
16MiB,30Sekunden ohne unveränderten autoritativen nativen Stempel. Benachbarte
Zeiträume werden begrenzt vorbereitet; vorhandene Monatsdaten decken Tag/Woche ab.
Entzug/Abmeldung invalidieren Kopien; keine ungefragte persistente Browserablage.

## Reguläre Lumen-Werkzeuge

Server und MCP entdecken Kalender über lumen_inbox_calendars und lesen tatsächliche
Vorkommen mit lumen_inbox_calendar_events. lumen_inbox_calendar_search und
lumen_inbox_calendar_availability verwenden dieselben Such-/Freizeitenverträge.
Private Kalenderwerkzeuge benötigen auch auf Mobile den bestehenden Inbox-Scope.
Skill lumen-inbox dokumentiert Parameter, aktuelle Rechte und Originalverweise.

lumen_inbox_calendar_propose bereitet neue native Termine vor;
lumen_inbox_calendar_edit prüft aktuelle ID/Revision und erhält die vollständige
gewünschte Fassung. Ganze Serien nur ausdrücklich, Einzel-/Folgeserien derzeit im
gemeinsamen Editor. lumen_calendar_propose verwendet für verbundene Änderungen
Originalpfad/ETag und dieselbe unveränderliche Vorschau. Kein Modellwerkzeug
bestätigt seine eigene Änderung oder verwaltet Kalenderfreigaben.

## Optional offline

„Zeitraum offline speichern“ wählt bewusst die gerade sichtbaren Kalender und
Zeiten. Vorhandene Inbox-Verschlüsselung, Quote und flüchtige Schlüssel-Lebensdauer
werden wiederverwendet. Lesekopien gelten sieben Tage, eigene Entwürfe bleiben
erhalten; nur Lesekopien werden bei Quotenbedarf verdrängt. Eine Kopie ist kein
aktueller Rechte-/Verfügbarkeitsnachweis und keine Sicherung.

Die Offline-Inbox zeigt gespeicherte Agenda und eigene Terminentwürfe. Übertragen
prüft Anmeldung, heutige Schreibrechte und Originalrevision/Provider-ETag und
erzeugt nur einen persönlichen Vorschlag. Unklare Antworten behalten dieselbe
Kennung, eigene Texte und Leerzeilen bleiben erhalten. Kein automatisches Speichern
im Kalender, kein Einladungsversand, keine Konfliktüberschreibung oder Klartext-
Ausweichmöglichkeit. Serienänderungen bleiben online mit ausdrücklichem Umfang.

Browserfunktion und gespeicherte öffentliche Oberfläche sind von einem tatsächlichen
frischen Offline-Neustart einer nativen App zu unterscheiden. Neue reale Google-/
Microsoft-Einwilligungen und physischer Push sind eigenständige Abnahmeschritte;
Quelltests ersetzen diese nicht. Der jeweilige Installationsstand steht im
zugehörigen Auslieferungsbeleg, die Schritte in tasks/calendar-gap.md.
