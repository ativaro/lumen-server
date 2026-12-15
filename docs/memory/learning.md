# Lernen und Freigaben

## Vorschläge im normalen Lauf

Wenn du Gedächtnis und Lernen einschaltest, kann Lumen vor der Antwort von sich aus
einen Fakt, eine Vorliebe oder eine Entscheidung vorschlagen. Die Aussage muss von
dir stammen und dir auf Dauer nützen. „Ich möchte Antworten grundsätzlich in
Stichpunkten“ passt. „Bitte heute nur drei Stichpunkte“ gilt nur für diese Antwort.
Du siehst den Vorschlag unter „Erinnerungen prüfen“. Erst „Einmal erlauben“ macht
ihn zur Erinnerung. Bei einer Korrektur bleibt bis dahin die bisherige Fassung gültig.

**English.** With memory and learning on, Lumen can suggest a lasting fact,
preference or decision you shared if it will help you later. “I always use metric
units” is a preference. “Use metres for this example” is a one-off request.
You can review or decline each proposal. Only “Allow once” saves the change.

Die Anweisung gilt überall, wo der Lauf `lumen_memory_propose` verwenden darf,
auch in Routinen. „Anleitungen“ ist dafür nicht nötig. Ohne Lernen kannst du
Lumen bei eingeschaltetem Gedächtnis weiterhin ausdrücklich um einen Vorschlag
bitten. Zitate, fremde Quellen und Antworten des Assistenten sind keine Aussagen
der Person. Hat der Lauf oder sein Gespräch bereits Fremdes gelesen, kann das
Werkzeug daraus keine persönlichen Fakten, Vorlieben oder Entscheidungen
vorschlagen. Die Herkunft wird beim Werkzeugaufruf für das ganze Gespräch geprüft.

Nach persönlichen Antworten läuft vorerst zusätzlich die Lernprüfung. Sie prüft
ihre Funde gegen offene Vorschläge desselben Auftrags. Gleicher Titel, gleicher
Text, der wörtliche Beleg als Text oder dieselbe zu korrigierende Erinnerung
genügen für den Abgleich. Die erste Vorschau bleibt unverändert. Andere Funde
können hinzukommen. Bei vollständig anderer Formulierung können zwei Vorschläge
dieselbe Bedeutung haben. Der Lernstatus zählt nur die nachgelagerte Prüfung,
„Erinnerungen prüfen“ zeigt die Vorschläge beider Wege.

## Eigene Anleitungen

Eine Anleitung ist eine Erinnerung der Art `solution`: Titel der Aufgabe, erste Zeile
„Gilt, wenn …“, darunter die Schritte, die funktioniert haben. Es gibt dafür einen Weg:
`lumen_memory_propose` mit `kind: "solution"` im Lauf selbst. Sind Gedächtnis, Lernen und
Anleitungen eingeschaltet und hat der Lauf das Werkzeug (nicht im Teilauftrag, nicht wo
die Rechte des Laufs es nehmen), sagt ihm die allgemeine Anweisung, vor der Abschlussantwort
nach mehrstufiger gelungener Arbeit, nach einem Irrweg mit gefundenem Weg oder nach einer
Korrektur eine Anleitung vorzuschlagen oder die mitgegebene passende zu ändern; dieselben
Schritte für ein anderes Thema gelten als dieselbe Art Arbeit
(`GUIDES` in `rust/src/taskexec_engine.rs`, am Ende der Anweisung). Es folgt kein weiterer Lauf. Die Anleitung gilt
erst nach dem Erlauben und kommt dann beim Start mit ihrem Text mit. Ist „Anleitungen“
aus, wird eine neue abgelehnt und keine gelesen oder mitgegeben.

## Der nachgelagerte Lerner

Das konfigurierte Sprachmodell entscheidet semantisch in der Sprache der Unterhaltung. Der
Speicher prüft höchstens drei Vorschläge, exakte Belege aus der Nutzernachricht, Größen und
zulässige Ziele. Anleitungen schreibt und ändert er nicht. Es gibt keine sprachabhängigen
Schlüsselwortlisten.

Er läuft nach der Antwort als eigener Auftrag der Warteschlange (`lumen.memory.learn`), derselbe
wie beim gekoppelten Desktop: Die Läufe einer Person folgen nacheinander in der Reihenfolge, in
der die Antworten fertig wurden, und ein wartender belegt nichts. Seine fünf Minuten zählen ab
seinem Beginn.

Im Web bestimmst du, ob Lumen das Gedächtnis verwendet, aus Gesprächen lernt und
Anleitungen vorschlägt und wiederverwendet. Unter „Erinnerungen prüfen“ kannst du
jeden Vorschlag einzeln erlauben oder ablehnen. Erst mit „Einmal erlauben“ speichert
der Server eine neue Erinnerung oder eine Korrektur. Bis dahin bleibt die bisherige
Fassung gültig. Offene Vorschläge verfallen nach sieben Tagen.

Die Einstellungen gelten pro Konto, sind revisionsgebunden und ändern keine Syncrechte.
Für ältere Apps liefern `/api/memory/preferences` und `/bridge/memories/context`
weiterhin `automatic: false`. Beim Speichern ist das boolesche Feld optional und
wirkungslos. Ein früherer Wert in `memory_preferences.automatic` bleibt erhalten.
Das Merkmal `memory_meta.automatic` kennzeichnet die Herkunft aus der Lernprüfung.
Es bleibt auch nach dem Erlauben erhalten.

## Gekoppelter Desktop · 27.10.2026

Ein abgeschlossener nativer Desktopbeitrag kann dieselbe private Lern-Skill-Sitzung
wie Web und Mobile anstoßen. `/bridge/memory-learning` nimmt eine neue Aussage,
optional die vorherige Antwort und die erwartete Kontofreigabe entgegen. Der
vorhandene Outbox-/Workerweg führt ausschließlich `lumen.memory.learn` aus, niemals
den Desktopauftrag erneut. Bestehende lokale Erinnerungen oder Kandidaten werden
nicht übertragen; Idempotenz bindet die Ereignis-ID an den exakten Inhalt.

Gerät braucht `tasks` und `memory`; Konto und Desktop müssen Lernen ausdrücklich
erlauben. Die lokale Richtlinie „nur lokales Modell“ verhindert diese Übertragung.
Ändern sich Konto- oder Gerätefreigaben nach Annahme, verwirft der Lernagent die
alte Freigabe auch nach erneutem Einschalten. Der Desktop unterscheidet wartend,
gespeichert, prüfpflichtig, leer und fehlgeschlagen. Nach 60 Sekunden wird nur das
lokale Statuspolling beendet; das Ergebnis bleibt im Server-Gedächtnis prüfbar.
Es gibt keinen automatischen Wiederholungsversuch und keinen Chat-Altimport.

Im bewussten ungekoppelten Betrieb bleibt der vorhandene lokale Lernweg bestehen.
Die Optionen für Lösungswiederverwendung und automatische Übernahme auf Desktop
betreffen diesen lokalen Betrieb, dessen eigener Lernweg bis zur nächsten Desktop-Version
unverändert ist; gekoppelt entscheidet die Kontofreigabe.

Desktop-Prüfvorschläge liegen begrenzt (30) lokal und werden in Lumen Wissen geprüft.
Server verwendet die bestehenden unveränderlichen Vorschläge beim jeweiligen Auftrag.
Ein zusätzlicher, auf Lernwerkzeuge begrenzter Modelllauf startet nur nach
persönlichen Gesprächen,
nicht nach Routinen oder unpassenden gebundenen Projekt-/Code-Aufträgen. Ob ein
Gerätegespräch lernen darf, prüft der Server anhand seines aktuellen
Auftrags-, Konto- und Gerätevertrags; die Gerätequelle allein gewährt keine Rechte. Ohne funktionierendes
Modell bleibt die Unterhaltung gültig, der Lernstatus zeigt einen Fehlschlag; keine
automatische Wiederholung und kein nachträglicher Chat-Vollimport.

Der nachgelagerte Lerner schlägt für manuell bearbeitete Einträge keine Korrektur vor.
Vergessen entfernt die
aktive Erinnerung, lokale Warteschlangenkopien und verknüpfte Server-Vorschlagskopien.
Minimale Löschmarker und Hashes verhindern bekannte Wiederaufnahmen. Ein völlig neu
formuliertes sinngleiches Faktum ist damit nicht absolut erkennbar. Frühere Unterhaltungen
und externe Sicherungen werden durch „Vergessen“ nicht rückwirkend gelöscht.

Geprüft mit synthetischen Daten: reale Desktop-Speicher, native Vorschlagsfreigabe,
authentifizierte Server-API/PostgreSQL, Mock-Engine-Vertrag ohne Werkzeuge und echte
Web-Komponente mit Tastatur/320–1440 px. Das sind keine neuen Qualitätsmessungen eines
realen generativen Modells. Laufzeitinstallation und vollständige Projekt-/MCP-Parität
werden getrennt abgenommen.

## Reale Modellprüfung am 08.10.2026

Mit der vorhandenen DeepSeek-v4.1-flash-Verbindung über Ollama Cloud, OpenCode
1.18.34 und ausschließlich synthetischem Konto: japanische Vorliebe extrahiert,
als Vorschlag geprüft und freigegeben; englische Korrektur derselben ID mit
Revision 2. Der Extraktionslauf verwendete echte Inferenz; die vorangehende
Assistant-Bestätigung war eine Fixture. Dauer 16,55 Sekunden. Dies qualifiziert
diesen Ablauf und dieses Modell, nicht automatisch alle Sprachen oder Anbieter.
`tests/test_memory_learning_live.py` bleibt ausdrücklich opt-in.

## Freigaben und Lernergebnisse · 09.10.2026

Lumen Wissen → Gedächtnis zeigt die Anzahl nutzbarer und noch gesperrter
Erinnerungen. „Erinnerungen prüfen“ zeigt vollständige Inhalte; bis zu 100
explizit ausgewählte Fassungen werden atomar freigegeben. Ändert sich eine
Fassung vorher, wird nichts übernommen. Geräte/MCP können keine Freigabe setzen.
Der Desktop-Abgleich bietet einen direkten Einstieg in diese Serveransicht.

Eine reine Freigabe bewahrt automatische Herkunft und Bestätigung von Lösungen;
wirkliche manuelle Inhalts-/Kategorieänderungen schützen weiterhin vor automatischer
Korrektur. Synchronisierte Inhaltsänderungen bleiben erneut prüfpflichtig.
Server-Lernstatus zeigt übernommene Einträge und offene Vorschläge samt Gesprächslink.
Desktop meldet auch leere und fehlgeschlagene Lernläufe. Fehlerhafte Modellantworten
werden nicht mehr als erfolgreicher leerer Lernlauf angezeigt. Die Korrektur-Markierung
wird beim serverseitigen Lernen erhalten. Nachweise: tasks/memory-improvements.md.
