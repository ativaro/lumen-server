# CalDAV in Inbox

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

Abnahme: echter TLS-DAV-Testserver (Entdeckung, Anzeige, Schreibbedingung, Konflikt),
fremder Nutzer/Admin, Widerruf, URL-/XML-Angriffe, Unicode/Zeitzonen/Serien,
Parallelfreigabe/Abbruch, DE/EN und mobile Browserbedienung.

Referenzen: [CalDAV RFC 4791](https://www.rfc-editor.org/rfc/rfc4791.html),
[Principal discovery RFC 5397](https://www.rfc-editor.org/rfc/rfc5397.html),
[icalendar BSD-2-Clause](https://github.com/collective/icalendar/blob/v7.3.0/LICENSE.rst).
