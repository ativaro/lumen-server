# Lumen Wissen im Server

Die Menüführung folgt Lumen Wissen auf dem Desktop: links **Meine Notizen**,
**Gedächtnis** und die sichtbaren **Sammlungen**, daneben Suche und Notizliste,
rechts die geöffnete Notiz. Eine Sammlung öffnet ihre erste Notiz; erneutes
Anklicken der aktuellen Sammlung erhält die Auswahl und den Entwurf.

Im Notizkopf steht die Freigabe **Nur für mich** bzw. **Für Lumen freigegeben**.
In gemeinsamen Arbeitsräumen heißt der gesperrte Zustand **Für Lumen gesperrt**,
weil Bereichsmitglieder weiterhin Leserechte haben. Unter **Mehr** liegen
**Verschieben nach** und **Notiz entfernen**. Änderungen an Text, Sammlung oder
Freigabe werden mit **Speichern** übernommen. Der Zeitstempel steht unter dem Titel.
Bei schmalen Fenstern ordnen sich die Bereiche untereinander an.

Sammlungen bilden die Ordner der synchronisierten Notizen ab. Im Server lassen sich
auch leere Sammlungen anlegen, Notizen zuordnen und leere Sammlungen entfernen.
Eine Zuordnung ändert den synchronisierten Notizpfad mit derselben Konfliktprüfung
wie eine Textänderung. Ohne Sammlung liegen Notizen im Stamm des Notizbuchs.

Die Freigabe **Lumen darf diese Notiz verwenden** gilt für den Server. Neue und
bisherige Notizen sind zunächst nicht freigegeben. Nur freigegebene Notizen dürfen
als Auftragskontext, Routinequelle oder Notizübersicht verarbeitet bzw. an einen
ausführenden Desktop übergeben werden. Freigeben hängt eine Notiz nicht automatisch
an jedes Gespräch an. Die Auswahl erfolgt weiterhin beim Auftrag.

Widerruf wird vor Ausführung und beim Verlängern laufender Aufträge geprüft.
Bereits gesendete Inhalte lassen sich nicht zurückholen. Ausdrücklich angehängte
Kopien und bisherige Gesprächsergebnisse bleiben im jeweiligen Auftrag erhalten.
Die vorhandene Bestätigung für Erinnerungen bleibt separat.

Notizabgleich ist keine KI-Freigabe: Desktop-Änderungen erhalten die Freigabe im
Server, können sie aber nicht einschalten. Die lokale Desktop-Freigabe bleibt eine
eigene Einstellung. Bereichsmitglieder behalten ihre bestehenden Leserechte.

Abnahme: Sammlungen aus Desktoppfaden und leere Sammlungen, Zuordnung mit
Revisionskonflikt, private Standardwerte, Sperre vor Auftrag/Preview/Routine/
Desktop-Übernahme, Widerruf während Wartezeit, Kopienvertrag, Leser/fremdes Konto,
Browserablauf einschließlich Neuladen und kleiner Ansicht.

Verifiziert am 06.10.2026: 150 Servertests bestanden, sechs optionale Live-Tests
ausgelassen; zusätzliche gezielte Prüfungen für Kontext, Widerruf und Übergabe
bestanden. TypeScript-/Web-Build und Ruff erfolgreich. Chromium gegen echte API:
Sammlung anlegen/entfernen, Notiz verschieben, Freigabe speichern/widerrufen,
Neuladen und Deutsch/Englisch; keine Überbreite bei 320/768/1024/1440 px.
Der lokale HTTPS-Server und sein echter Queue-Worker wurden mit einem anschließend
entfernten Testkonto geprüft: gesperrte Inhalte fehlen im Bericht, Kontextzugriff
wird verweigert, Zuordnung und Widerruf bleiben gespeichert. API-/Worker-Dateien
stimmen mit dem geprüften Quellstand überein. Kein Modellaufruf mit privaten Daten.

Menüabnahme am 06.10.2026: TypeScript-/Web-Build und Chromium gegen echte API
bestanden. Neue Sammlung/Notiz, wiederholte Auswahl, Entwurf bei abgebrochenem
Wechsel, Suche, Gedächtnis, Freigabe/Widerruf, Verschieben, Neuladen und Entfernen
geprüft. Leser können weder bearbeiten noch freigeben, verschieben oder löschen.
Deutsch/Englisch sowie 320/768/1024/1440 px geprüft; auch das offene Mehr-Menü
bleibt im Fenster. Wiederholbarer Browsercheck in `scripts/check_wissen_browser.cjs`
mit einem angemeldeten Wegwerfkonto auf einem lokalen Testserver; Umgebungsvariablen
und Aufruf stehen im Skript. Er entfernt nur seine eigene Testnotiz und Sammlung.
