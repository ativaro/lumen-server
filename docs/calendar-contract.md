# Kalender in Lumen Inbox

## Native private und gemeinsame Kalender

Lumen-Kalender haben eigene Termine und ausdrückliche Freigaben pro Kalender.
Nur angemeldete Lumen-Nutzer desselben Servers können eingeladen werden.
„Ansehen“ erlaubt Lesen; „Bearbeiten“ zusätzlich Terminänderungen. Erst die
Annahme macht Termine sichtbar. Nur der Eigentümer verwaltet Freigaben;
Widerruf, Verlassen und Ausblenden werden bei neuen Zugriffen unmittelbar geprüft.
Andere Projekt- oder Gerätefreigaben werden dadurch nicht erteilt.

Monat und Agenda verwenden dieselben Panorama-Bausteine wie externe Kalender.
Termine unterstützen Zeitzonen, ganztägige und mehrtägige Einträge, wöchentliche
und monatliche Serien sowie Erinnerungen. Serien werden insgesamt bearbeitet;
Einzelausnahmen sind nicht implementiert. Teilnehmende sind Informationen im
Termin: Es werden keine Einladungsmails automatisch versendet. Für native
Erinnerungen werden die vorhandenen Lumen-Mitteilungen und Ruhezeiten verwendet.

Ein übernommener Mailtext ist eine Kopie und in einem geteilten Kalender sichtbar.
Der private Originalmail-Verweis bleibt beim Ersteller. Modelle und MCP können
freigegebene Kalender lesen und neue Termine vorschlagen. Erst persönliche
Freigabe der unveränderlichen Vorschau erstellt den Termin; Berechtigungen werden
dabei erneut geprüft. Kein Modellwerkzeug verwaltet Kalenderfreigaben.

## CalDAV-Konten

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
