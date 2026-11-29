# Lumen Mitdenken

Erste Erweiterung für appübergreifende Proaktivität: Lumen Projekte beobachtet
ausgewählte Notizen aus Lumen Notes, Aufgaben und verknüpfte Drive-Dateien. Änderungen werden
gegen das gespeicherte Projektziel und den eigenen Beobachtungsauftrag geprüft. Belegte Vorschläge erscheinen in Lumen Heute und im Projekt.

## Verwendung

1. In Lumen Notes die gewünschten Notizen für die KI freigeben.
2. Im Projekt den Reiter Mitdenken öffnen und ein Projektziel speichern.
3. Notizen, Projektaufgaben, Drive-Dateien, Beobachtungsauftrag und Prüfintervall wählen und Mitdenken aktivieren. Diese Auswahl umfasst
   ausdrücklich auch zukünftige Fassungen der gewählten Quellen und Änderungen am Projektplan.
4. Bei relevanten Änderungen erscheinen Begründung, nächster Schritt und genaue
   Quellenbelege. Die Meldungszentrale öffnet Lumen Heute mit dem betroffenen Projekt.
5. Erledigt, Nicht relevant und In einer Stunde speichern Feedback zum Vorschlag.
   Zurückgestellte und bewertete Vorschläge lassen sich anzeigen und wieder öffnen.

Ohne zusätzliche Vorbereitungsfreigabe erstellt die Beobachtung keine Inhalte.
Eine ausdrücklich gewählte Notizsammlung beziehungsweise Mailentwürfe darf Lumen
über die vorhandenen Werkzeuge vorbereiten. Originalquellen bleiben unverändert;
Mails werden nicht versendet und Termine nicht geändert.
Mitdenken ist anfangs aus und jederzeit pausierbar. Bestehende feste Projektkopien
und Kontextreferenzen werden nicht auf eine laufende Beobachtung umgestellt.

## Technischer Ort

- `rust/src/project_watch.rs`: Konfiguration, ereignisgesteuerte Prüfung, Fassungsbindung,
  validierte Quellenbelege und revisionsgeschütztes Feedback.
- `rust/src/routines.rs`, `rust/src/worker.rs`, `rust/src/engine_process.rs`: vorhandene Ausführung und Jobwarteschlange; keine zusätzliche Modellinstanz. Rechte und Quellen werden direkt vor dem
  Modellaufruf und vor Veröffentlichung erneut geprüft.
- `server/migrations/067_project_watch.sql`: additive Felder auf Routinen, Aufträgen
  und Befunden. Migration 105 trennt die Projekt-ID vom technischen Speichercontainer.
  Projektmitgliedschaft und Quellenrechte werden unabhängig mit RLS geprüft.
  Kontoweite Originale wechseln durch eine Projektverknüpfung weder Besitzer noch Rechte.
- `web/src/project-watch.tsx`: Lumen Heute und Projekte → Mitdenken, DE/EN.

## Grenzen

Eine Beobachtung pro Person und Projekt, 1–20 Notizen, Projektaufgaben oder Drive-Dateien, höchstens 200
Projekteinträge und insgesamt 60.000 Zeichen Kontext. Die bestehenden 24
automatischen Läufe pro Person innerhalb von 24 Stunden, die Ruhezeit und die
Sperre paralleler Läufe derselben Routine gelten weiterhin. Geänderte Quellen
blenden veraltete Vorschläge bis zur nächsten erfolgreichen Prüfung aus.

Ein abgestürzter Worker markiert einen abgelaufenen Lauf als unterbrochen.
Fehlgeschlagene und unterbrochene Prüfungen werden im nächsten Intervall erneut
versucht, höchstens dreimal pro Quellenstand beziehungsweise geplantem Prüfzeitpunkt.
Danach bleibt ein sichtbarer Fehler, bis eine Quelle geändert oder die Beobachtung
erneut aktiviert wird. Die Ruhezeit und das gemeinsame Tageslimit gelten auch hier.
Bereits gespeicherte Vorbereitungen bleiben über ihre Werkzeugquittungen bekannt;
ein Wiederholungsversuch erzeugt für dieselbe Quelle und Fassung keine zweite Kopie.
Feedback gilt pro stabilem Befundschlüssel; das Modell erhält daraus kein
allgemeines persönliches Präferenzprofil. Exakte Zitate werden geprüft,
die inhaltliche Interpretation bleibt eine Modellantwort.

Eine erneute Bestätigung desselben Befunds aktualisiert seine bestehende Meldung
und Quellenbelege, ohne Erledigt-, Gelesen- oder Später-Entscheidungen zurückzusetzen.
Entfällt der Befund, wird die Meldung automatisch geschlossen, ohne dies als
persönliche Erledigt-Rückmeldung zu speichern. Fehler derselben Prüfung teilen eine
Meldung; nach erfolgreicher Prüfung wird auch diese geschlossen.

Der Projektbeobachter verwendet ausgewählte Servernotizen, Projektaufgaben und Drive-Dateien.
Die Fassung und der Quelltyp gehören zu jedem Beleg. Bei Drive-Dateien bleibt
die Auswahl an die verknüpfte Dateifamilie gebunden. Neue Inhalte werden mit der
zuletzt erfolgreich beobachteten Dateiversion verglichen; reine Umbenennungen
starten keinen neuen Modelllauf. Alte und neue Belege öffnen ihre jeweilige Datei.
Der gemeinsame Dokumentleser bleibt für Extraktion und Dateiprüfung zuständig.
Liefert er nur Metadaten oder einen unvollständigen Abschnitt, wird kein vollständiger
Vergleich behauptet; der Prüfstatus zeigt die fehlende Lesbarkeit beziehungsweise das Lesebudget. Archivierte Aufgaben werden
nicht mehr gelesen; unveränderte Ereignisstände starten keinen weiteren Lauf.
Weitere proaktive Quellen haben eigene Verträge; sie erweitern diese Freigabe
nicht automatisch. Aktuelle Desktop-Projekte und Notes öffnen dieselben Server-Apps.
Der ältere Notizabgleich bleibt ein [Kompatibilitätsweg](note-sync.md).
Die unten stehende Abnahme vom 08.10.2026 behauptet keinen aktuellen Installationsstand.

## Verifikation am 08.10.2026

- Gesamtsuite in einer frischen, anschließend entfernten Datenbank: 222 bestanden,
  14 opt-in Tests übersprungen, 110,90 Sekunden. Ruff und Web-Produktionsbuild
  bestanden. Bestehende Buildhinweise zu Browser-`crypto` und großen Chunks bleiben.
- API/Scheduler/Worker: Quelländerung, Fremdzugriff, Rollenwiderruf, KI-Widerruf,
  veraltete Fassungen, erfundene Zitate, Feedbackkonflikt, Wiederholung ohne neue
  Meldung, Ruhezeit, Archivierung und Wiederanlauf. Tests in `test_project_watch.py`.
- Engine-Vertrag: Widerruf während Sitzungsaufbau verhindert die Übermittlung
  des Quelltextes für beide Promptpfade (`test_engine_contract.py`).
- Separater echter Modelltest: lokales Qwen3-4B über verifiziertes TLS, gepinntes
  OpenCode 1.18.34 und unveränderter Worker. Geänderte Lieferung am 24. Oktober
  gegenüber Einbau am 19. Oktober wurde mit echtem Zitat und nächstem Schritt
  erkannt. `test_project_watch_with_real_model`: 1 bestanden, 67,32 Sekunden.
- Browser gegen isolierte API/PostgreSQL: Aktivierung, Quellenöffnung,
  persistentes Feedback, Meldung → Lumen Heute, DE/EN, Tastatur und Entwurfsschutz.
  Karten bei 320/390/768/1440 Pixeln ohne horizontalen Überlauf; Screenshots visuell geprüft.
  Im Browser wurde ausschließlich die Modellantwort durch eine kontrollierte
  Fixture ersetzt; der separate Modelltest verwendet echte Inferenz.
- Derselbe Kernablauf wurde gegen die fertigen Webdateien erneut geprüft
  (Aktivierung zuvor über API/Web, Vorschlag, Meldungsnavigation, Feedback, DE/EN).
  Keine Anwendungsfehler; erwartete Startantwort 401 vor Login und fehlendes Favicon.
- Unabhängige statische Prüfung: drei Befunde zu Freigabeprüfung, Meldungsduplikaten
  und Meldungsnavigation behoben und im fokussierten Review bestätigt.

Lokale Prüfbelege stehen unter `.runtime/project-watch-*.log` und
`.runtime/project-watch-*.png`. Testkonten und Datenbanken sind isoliert;
keine Veröffentlichung oder Produktivmigration gehört zu diesem Nachweis.
Browserfixture, Datenbank, lokale Modellprozesse und TLS-Testcontainer wurden
entfernt bzw. beendet. Der zuvor gestoppte Entwicklungs-PostgreSQL wird nach den
Prüfungen wieder gestoppt.

## Gewählte Inbox- und Kalenderquellen

Im Projektjournal können zusätzlich ein vorhandenes Mailkonto mit genau einem Ordner
und ein zugänglicher Lumen-Kalender mit einem Zeitraum von höchstens90 Tagen gewählt werden.
Je Ordner werden höchstens die fünf aktuellen Nachrichten vollständig gelesen;
Lesestatusänderungen allein lösen keine neue Analyse aus. Termine werden über denselben
Kalenderleser wie in Inbox geladen. Eine Entfernung aus dem Zeitraum bedeutet nicht
automatisch eine Absage. Der Modellauftrag muss sich auf die tatsächlich gelieferten Belege stützen.

Die Auswahl wird in der vorhandenen Routine gespeichert, ohne neue Zugangsdaten,
Datenübernahme oder Kopie der Mailtexte. Der vorhandene verschlüsselte Zugang und
aktuelle Kalenderrechte werden erneut geprüft. Widerruf stoppt die Beobachtung.
Vor Veröffentlichung werden Inhalte nochmals verglichen; Teiltexte werden abgewiesen.
Die Beobachtung sendet keine Mail und verändert keine Termine. Externe CalDAV-Konten
sind weiterhin in Inbox nutzbar; dieser Kalenderbeobachtungsweg verwendet Lumen-Kalender.

## MCP-Dienste als Quelle

Ein bestehender persönlicher Dienstzugang muss separat für das Projekt freigegeben sein.
Danach kann eine konkrete Lesefunktion mit sichtbaren Parametern als Quelle gewählt werden.
Nur Werkzeuge mit `readOnlyHint=true` und ohne `destructiveHint=true` sind auswählbar.
Lumen ruft für diese Beobachtung keine anderen Dienstwerkzeuge auf. Eine solche Kennzeichnung
ist ein Vertrag des MCP-Anbieters, keine Sandbox für einen bösartigen Dienst. Nutze dort
einen passend beschränkten Zugang.

Der Worker übergibt eine kurzlebig signierte Leseanforderung an die vorhandene API.
Diese nutzt den bestehenden Credential-Relay samt Zielprüfung, Größen- und Zeitlimit.
Vault-Geheimnisse verbleiben in der API und werden nur während einer gültigen Freigabe
verwendet. Der Modellkontext enthält das gelesene Ergebnis und Quellenbelege, keine
Verbindungsgeheimnisse. Aktuelle Eigentümerschaft, Projektfreigabe und Revision werden
vor und während des Abrufs sowie vor Veröffentlichung geprüft. Ein Widerruf stoppt
die Beobachtung. Es entstehen keine neuen dauerhaften Dienstfreigaben.

## Intervall und laufende Prüfungen

Das Prüfintervall ist im Projekt einstellbar, mindestens15 Minuten. Die Ruhezeit und
das einstellbare Kontobudget für automatische Modellaufträge gelten weiterhin.
Externe Quellen werden über die vorhandene dauerhafte Jobwarteschlange gelesen;
pro Worker laufen maximal zwei Quellenprüfungen gleichzeitig. Der zentrale Scheduler hält
während eines Netzabrufs weder seine globale Sperre noch die Routine gesperrt.
Eine währenddessen pausierte oder geänderte Beobachtung erzeugt keinen alten Modellauftrag.
Gleicher Inhalt erzeugt weiterhin keinen neuen Modelllauf. Temporäre Transportfehler
bleiben mit einem sichtbaren Hinweis bis zum nächsten Intervall aktiv; entzogener
Zugriff stoppt die Beobachtung und verlangt eine bewusste erneute Freigabe.

Quellenbelege dürfen ausschließlich die ausgewählten Quellen mit exakter Art,
ID, Revision und Textstelle nennen. Projektzeilen liefern den Planungskontext.
Bei ungültigen Belegen erhält das Modell einmal die Gelegenheit zur Korrektur;
erneut ungültige Antworten werden ohne Veröffentlichung zurückgewiesen. Vor
diesem zusätzlichen Modellaufruf werden die aktuellen Rechte erneut geprüft.

## Vom Hinweis zur Aufgabe

„Als Aufgabe planen“ öffnet eine Prüfung des Titels und Aufgabentexts. Erst
„Übernehmen und öffnen“ legt eine gewöhnliche Projektaufgabe an; Verwerfen schreibt
nichts. Der geprüfte Text ist für Projektmitglieder sichtbar. Ein Herkunftsverweis
führt zum ursprünglichen Modellauftrag, soweit dessen eigene Freigabe noch besteht.
Doppelklick und Wiederholung nach Verbindungsabbruch öffnen dieselbe Aufgabe ohne
spätere Änderungen zu überschreiben. Der stabile Befundschlüssel bezeichnet eine
Aufgabe; liegt sie im Papierkorb, wird sie dort ausdrücklich wiederhergestellt.

Im normalen Aufgabeneditor lassen sich Text, Fälligkeit, Erinnerung und eine
vorhandene Code-Aktion wählen. Übernahme bedeutet weder „erledigt“ noch eine
Aktionsfreigabe. Die vorhandenen Code-Prüfungen und persönlichen Erinnerungsregeln
gelten unverändert. Es gibt keine neue Migration oder zweite Aufgabenverwaltung.

Das KI-Budget in Heute → Mitdenken zählt automatisch gestartete Modellaufträge
über rollierende 24 Stunden, einschließlich der KI-Schritte in Code. Der Server
liefert 96 als Standard und erlaubt pro Konto einen engeren oder weiteren Rahmen.
Betreiber setzen den Standard mit `LUMEN_AUTOMATIC_MODEL_BUDGET` und die Obergrenze
mit `LUMEN_AUTOMATIC_MODEL_MAX` (ab Werk 512, maximal 4096). Ein Achtel des Limits,
höchstens acht Plätze, bleibt für tatsächlich fällige Wiedervorlagen verfügbar.
Mehrere Modellrunden innerhalb desselben Auftrags zählen als ein Start. Manuelle
Aufträge, einfache Erinnerungen und modellfreie Routineberichte verbrauchen keine Plätze.

Bei einer Rückkopplung über intern zuordenbare Änderungen pausiert nur der
betroffene Ablauf. Drei aufeinanderfolgende fällige Prüfungen innerhalb von
15 Minuten mit identischen Quellen, Befunden und Vorbereitungsergebnissen
halten das Thema vor der nächsten gleichen Wiedervorlage an. Dasselbe gilt für zwei wechselnde Zustände, die sich dreimal in diesem Fenster wiederholen. Erneut aktivieren
lässt es sich nach Prüfung von Ziel und Auslöser. Bei externen Ereignissen ohne
Lumen-Herkunft drosselt Lumen kurze Serien, ohne sie als erwiesene Schleife zu melden.
