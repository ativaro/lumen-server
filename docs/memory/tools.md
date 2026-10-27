# Gedächtnis-Werkzeuge

Desktop und Server können berechtigte Erinnerungen suchen/auflisten, aktuell lesen,
neue Einträge oder Korrekturen vorschlagen und Vergessen zur Prüfung vorlegen.
Korrekturen verwenden dieselbe ID und die gelesene Revision; Vergessen wird erst
in der lokalen Gedächtnis- bzw. Web-Auftragsvorschau angewendet. Werkzeuge können weder
das Gedächtnis aktivieren noch ihre eigenen Vorschläge bestätigen.

Desktop-Projektgrenzen stammen vom Arbeitsverzeichnis des gestarteten MCP-Prozesses.
Der frühere `directory`-Parameter ist nur noch als identischer Kompatibilitätswert
zulässig; das Modell kann damit kein anderes Projekt auswählen. Ein Engineprozess
für ein anderes Arbeitsverzeichnis muss dort gestartet werden. Globale Erinnerungen
bleiben verfügbar. Stabile projektübergreifende Zuordnungen sind ein eigener Schritt.

Server bindet Konto und internes Speicherziel an den Auftrag. Werkzeugquellen speichern zusätzlich
ihre Revision. Bei Korrektur, Widerruf oder ausgeschaltetem Gedächtnis werden alte
Werkzeugantworten nicht erneut als aktueller Kontext übergeben. Vor Migration 074
unversionierte Werkzeugquellen lassen sich nicht verlässlich nachqualifizieren:
dafür ist eine neue Anfrage erforderlich, statt alte Ergebnisse still zu verwenden.

Die nativen HTTP-MCP-Verträge (Lesen, Vorschlag, menschliche Freigabe, Vergessen,
frische Folgeanfrage, Rechte und verlorene Antwort) sind synthetisch getestet.
Der native Standardpfad verwendet seit dem Quellvertrag vom 22.10.2026 denselben
aktuell berechtigten Server-App-Katalog wie die strukturierte Ausführung.
`LUMEN_NATIVE_MEMORY_TOOLS=false` bleibt der ausdrückliche Opt-out. Geräte-,
Projekt-, Code- und Lernrechte werden dadurch nicht erweitert; siehe
[nativer Ausführungsvertrag](../native-memory.md). Eine echte Modellqualifikation
und produktive Aktivierung sind getrennte Schritte.

## Reale Prüfung der erweiterten Werkzeuge

08.10.2026: `tests/test_native_tools_live.py`, OpenCode 1.18.34 und
Ollama Cloud / DeepSeek-v4.1-flash, synthetisches Konto mit explizit aktiviertem
Gedächtnis. Native Skill-Ladung, Suche, vollständiges Lesen, Korrektur derselben
ID, Vergessen-Vorschlag, Freigabe und erneute leere Suche aus frischen Sitzungen
bestanden (60,37 Sekunden). Keine privaten Inhalte im Test. Nur diese geprüfte
Modellkonfiguration ist damit für diesen Ablauf qualifiziert. Das war eine Modellqualifikation des damaligen Opt-in-Pfads; der aktuelle
Quellvertrag nutzt den oben beschriebenen nativen Standardpfad. Dies ist keine
erneute Bestätigung einer installierten Version.

Freigegebene Servernotizen verwenden nun denselben Unicode-/Hybrid-Suchkern wie
Erinnerungen. Vor dem Ranking werden aktuelle Ressourcenrechte, Empfängerkreis, Löschstatus und KI-Freigabe
gefiltert, danach Freigabe und Revision erneut geprüft. Notiz- und Gedächtnisindex
sind getrennt; auf dem Server teilen sie den dauerhaft geladenen Suchdienst,
am Desktop den lokalen Modellprozess. Beide Wege halten die Berechtigungsgrenzen ein. Änderungen
oder Widerruf entfernen auch Notizvektoren. Ohne installiertes Modell bleibt die
gemeinsame Textsuche verfügbar. Notizwerkzeuge benötigen keine zusätzliche Freigabe
persönlicher Erinnerungen; die vorhandene explizite Notizfreigabe bleibt maßgeblich.

## Kontextquellen im Gespräch

Die aktuelle Desktop-Anfrage zeigt nach dem Absenden ihre Kontextquellen.
Kontoweite Quellen öffnen den gemeinsamen Servereditor, bewusst lokale Quellen
den lokalen Gedächtniseditor. Vergessen verwendet die jeweilige Revisionsprüfung
und Freigabe. Beim Gesprächswechsel wird die Liste geleert. Der gekoppelte Abruf
verwendet den aktuellen Serverbestand und validiert ihn vor dem Absenden erneut;
der alte periodische Lesespiegel wird nicht als Gesprächskontext verwendet.

Der Server speichert ab Migration 075 nur ID/Revision des vorbereiteten Kontexts
am Auftrag. Native Werkzeugquellen ergänzen diese Liste aus den vorhandenen
Werkzeugquittungen. `GET /api/tasks/{id}/sources` prüft aktuellen Zugriff,
Freigabe und Version; vergessene/widerrufene Quellen behalten keinen zusätzlichen
Titel-/Textcache. Die Liste beweist keine tatsächliche Verwendung in der Antwort.
Automatischer Kontext umfasst höchstens sechs Erinnerungen und vier freigegebene
Notizen, jeweils begrenzte Ausschnitte; explizite Anhänge bleiben separat.
Änderung oder Entzug einer Kontextquelle stoppt auch die Wiederverwendung einer
vorherigen Antwort im Folgeauftrag. Eine neue Anfrage liest den aktuellen Stand.

Geprüft: 25 Server-Vertragsprüfungen (eine zusätzliche echte Modellsuche bleibt
opt-in), 24 native Prüfungen; Browserpfad Quelle öffnen → korrigieren → geänderte
Fassung anzeigen → vergessen. Vollständige Datenbank-Wiederherstellung siehe
[sync.md](sync.md). Historischer persönlicher Zwischenstand vom 08.10.2026 (siehe installation.md);
Projektkontext und vollständige Abrufparität bleiben offen.
