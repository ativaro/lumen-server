# Lumen: native Gedächtniswerkzeuge

Dieses Dokument beschreibt den Quellvertrag vom 22.10.2026 für den nativen
Standardpfad normaler Assistant-Aufträge. Frühere Abnahmen sind unten
als historische Nachweise abgegrenzt; sie belegen keine Installation oder erneute
Live-Modellabnahme des aktuellen Account-Kandidaten. Der nachgelagerte native
Lerner vom 13.10.2026 wird unabhängig davon durch die persönlichen Lernschalter
gesteuert; siehe [Server-Lernen](memory/learning.md).
Der native Pfad ist der einzige Weg normaler Assistant-Aufträge mit Werkzeugen: Es gibt keinen
Schalter und keine strukturierte Ersatzausführung mehr (Stufe „Entscheidungsschleife“, 01.12.2026).
Der historische Name dieses Dokuments beschränkt den aktuellen Katalog nicht auf Gedächtniswerkzeuge.

## Ablauf und Einbauorte

`rust/src/taskexec.rs` (`connected`) wählt für Assistant-Aufträge mit aktivierten Werkzeugen den nativen
Pfad, auch wenn die Person dem Auftrag Dienste übergeben hat (deren Werkzeuge:
[Dienstzugänge](service-access.md)); für Routinen gilt die Auftragsberechtigung (`mcp_tasks::tool_connection`).
Der nachgelagerte Lerner wird dadurch nicht auf einen anderen Ausführungspfad umgestellt.

`rust/src/engine_process.rs` startet unter `engines/<user>/account/native/<lauf-id>` ein
eigenes temporäres Engine-Profil mit dem gewöhnlichen
`skill`-Werkzeug und einem MCP-Server. Die freigegebenen Skills `lumen-memory`,
`lumen-audio` und `lumen-service-access` werden passend zum Auftrag entdeckt.
Die Engine führt die Modell-/Werkzeug-
Schritte selbst aus.
Lumens Systemtext steht in diesem Profil als `config/lumen-system.md`, das die Engine vor jedem
Modellschritt liest (`instructions`). So gilt er auch weiter, nachdem die Engine die Sitzung verdichtet hat.

`rust/src/tool_dispatch.rs` veröffentlicht denselben aktuell berechtigten
Server-App-Katalog wie sein `catalogue`, einschließlich
beispielsweise Diagnose, Systemstatus und Routinen. Es gibt keine zweite starre
Teilmenge. Auflistung und Aufruf prüfen die bestehenden Geräte-, Gedächtnis-,
Projekt-, Code- und Auftragsrechte; `execute` prüft sie bei der tatsächlichen
Ausführung erneut. Code-Dateiwerkzeuge erscheinen nicht außerhalb ihres
vorhandenen privaten Code-Auftrags. Dies behauptet keine Verfügbarkeit aller
lokalen Desktop-Werkzeuge auf dem Server. Vault-Anfragen
übernehmen keine Zugangswerte ins Modell und benötigen ihren eigenen expliziten
Freigabeschritt. Der nachgelagerte Lerner erhält stattdessen nur seine zwei
Werkzeuge für Lernkontext und Kandidatenabgabe.

Ein serverseitig erzeugter Zugang bindet die Verbindung an genau Auftrag,
Generation und Konto. Das interne Speicherziel des Auftrags dient der bestehenden
Zugriffs- und Empfängerprüfung; es ist kein globaler Produktkontext und kein
Modellparameter. Die Sandbox erlaubt den zugewiesenen Werkzeugport und die
ausdrücklich konfigurierten Ports persönlicher Remote-MCP-Verbindungen;
[Dienstgrenzen und Widerruf](remote-mcp.md) gelten zusätzlich. Der Zugang und
das temporäre Profil enden mit dem Lauf.

Der native Skill-Lader verwendet OpenCodes normalen Ripgrep-Unterprozess.
Der Starter (`lumen-backend isolate`) erlaubt dafür ausschließlich in diesem nativen Pfad bereits
verbundene AF_UNIX-SOCK_STREAM-Paare als Prozess-Pipes, optional mit CLOEXEC/NONBLOCK.
Datagramm-/SEQPACKET-Paare und die normale Erzeugung von Unix-Sockets bleiben
gesperrt. Diese engere Grenze ist ab Landlock ABI 6 möglich und wurde auf dem
Talos-Kernel mit ABI 7 geprüft; die früher breite Socketpaar-Freigabe benötigte ABI 9.
Bestehende und Offline-Pfade behalten ihre vollständige Socketpaar-Sperre.

`rust/src/tool_dispatch.rs` und `rust/src/proposal_api.rs` verwenden die vorhandenen
Fachrechte und Aufrufbelege. Korrekturen nehmen die bestehende Erinnerungs-ID samt
Revision an. Die Vorschau speichert den vorherigen Inhalt und seine Herkunft;
die Bestätigung aktualisiert genau diesen Eintrag und verweist auf den neuen
Quellauftrag. Doppelte Bestätigung, konkurrierende Änderung oder entzogene Freigabe
verhindern die Übernahme. Ein unklarer Schreibausgang stoppt den Lauf und seine
automatische Wiederholung.

`web/src/proposals.tsx` zeigt diese Änderung als „Erinnerung aktualisieren“ (bei einer
Anleitung „Anleitung ändern“, eine neue als „Anleitung speichern“) mit
vorherigem und vorgeschlagenem Inhalt. Nur „Einmal erlauben“ speichert sie. Dieselbe
Karte steht am Auftrag und, für alle offenen Merkvorschläge der Person, im Dialog
„Erinnerungen prüfen“ (`GET /api/memory/review`). Jeder Vorschlag, auch zu einer Notiz,
wartet sieben Tage.
Ein neuer Lauf liest die bestätigte Fassung erneut über das Werkzeug.
Auch die nachgelagerte Lernprüfung legt nur Vorschläge vor. Erst wenn die Person
eine Korrektur erlaubt, ändert sich die gespeicherte Erinnerung.
Erreicht ein Ziel mehr Leser als das Gespräch,
bleibt der Vorschlag manuell und zeigt einen Veröffentlichungshinweis. Eine erst
nach Erstellung erweiterte Leserschaft einer unmarkierten Vorschau verlangt einen
neuen Vorschlag (409). Kontoweite Leserechte erlauben keine automatische Weitergabe.

## Kontext und Cache

Stabile Agentenanweisungen, Skillbeschreibung und Persona werden von wechselnden
Auftragsdaten getrennt. Jeder Lauf bekommt beim Start die Erinnerungen, die zu seinem
Auftrag passen (höchstens sechs, zusammen höchstens 12 000 Zeichen, `MEMORY_CHARS` in
`rust/src/taskexec.rs`; je Erinnerung ihr Text bis 1 900 Zeichen, nicht der Ausschnitt des
Suchmodells), und hat daneben die Gedächtnis-Werkzeuge; pauschal vorangestellt
wird nichts. Eine Anleitung ist eine Erinnerung der Art `solution`
([Server-Lernen](memory/learning.md#eigene-anleitungen)). Es gelten die Rechte des Laufs: nichts bei ausgeschaltetem Gedächtnis, ohne
Gedächtnisrecht des Geräts, in der Frage eines Mitglieds, in Projektgesprächen
und in Ablaufschritten, die nur lokale Inhalte lesen. Mitgegebene Erinnerungen
zählen nicht als gelesenes Privates (außer einer, die selbst Fremdes enthält): Ein Lauf ohne Zuschauer
behält mit ihnen und Fremdem seine Dienste und das Netz ([Handeln](acts.md)); mitgegebene Notizen zählen. Eine nur geänderte
Erinnerung beendet weder Lauf noch Gespräch; eine gelöschte oder entzogene beendet beide,
auch wenn der Lauf in seiner Engine-Sitzung fortsetzen würde, und der Auftrag sagt das und
dass ein neues Gespräch beginnt (`MEMORY_GONE`). Notizen bekommt nur ein Lauf
ohne Werkzeuge mit; die anderen suchen sie selbst.
Die Werkzeuge verwenden `rust/src/memory_retrieval.rs`: begrenzte Textsuche mit
Seitennavigation und lokalem Bedeutungsmodell. Unterstützte Serverpakete liefern
das geprüfte Modell samt gepinnter ONNX-Runtime-Bibliothek bereits unter `/opt/lumen-memory` mit;
der native Worker lädt es beim Start in seinem Speicherbudget (`rust/src/worker/encoder.rs`).
Es gibt dabei keinen Download. Das Modell bleibt zwischen Anfragen geladen;
API und Worker nutzen denselben privaten Unix-Socket unter dem Datenverzeichnis.
Das Modell läuft im Worker-Prozess selbst; nach einem Worker-Neustart wird es neu geladen.
Ein explizites `LUMEN_MEMORY_HOME` hat Vorrang (Tests, eigene Builds); eine
Einrichtung zur Laufzeit gibt es auf dem Server nicht. Der Modell-Lock liegt bei Nutzung des Pakets
auf dem gemeinsamen Datenvolume; API und Worker laden zusammen höchstens ein
Suchmodell. Pro Anfrage gelten Frame-/Zeit-/Quellenlimits. Der Modellprozess
erhält keine Datenbankzugänge. Autorisierte Snapshots werden ausschließlich im
Aufrufer unter dem bestehenden ACL-Lock vorbereitet; der Dienst prüft vor jedem
Indexschritt Revision und Digest. Widerruf entwertet damit auch wartende Arbeit.
Ein begrenzter Hintergrundabschnitt setzt den Index fort; Suchanfragen haben
Vorrang. Fehlende oder fehlerhafte Dienste behalten Textsuche.
Gedächtniseinstellungen und KI-Freigaben werden dadurch nicht aktiviert.
Der Desktop hat seine eigene lokale Suche; der Server-Encoder ist nativ
(`rust/src/memory_encoder.rs`), der Python-Dienst `memory_service.py` ist entfernt.
Das Standardimage wird auf einem unterstützten Linux-x86_64-AVX2-Buildhost gebaut;
andernfalls bricht der Build ab, statt ein unvollständiges Suchpaket auszuliefern.
Die Datenbank liefert
aktuell zugängliche und für KI freigegebene Quellen; bei geteilten Antworten
werden ungeeignete Kandidaten vor Ranking und Seitennavigation ausgeschlossen.
Revision, Einwilligung und Rechte werden vor Verwendung erneut geprüft. Der
Suchcache liegt unter `memory-index/accounts/<user>`; Widerruf invalidiert auch
die erhaltenen Alt-Caches. Cachetreffer erteilen keine zusätzlichen Leserechte.

Engine und Provider übernehmen ihr normales Prompt-Caching. `tasks.engine_trace`
(Migration 068) speichert native Werkzeugzustände, geladene Skillnamen und die
gemeldeten Tokenwerte. Es speichert keine zusätzlichen Quelltexte oder Zugangsdaten.
Fehlende Nutzungsdaten sind unbekannt; Null ist kein belegter Treffer. Cache ersetzt
weder die Datenbank noch Kontextgrenzen. Wiederverwendung zwischen unabhängigen
Läufen ist providerabhängig und wird nicht aus Treffern innerhalb eines Laufs abgeleitet.

## Prüfwege für den aktuellen Quellvertrag

- `tests/test_native_tools.py`: echter MCP-HTTP-Transport, falscher/abgelaufener
  Zugang, fremdes Konto, Quellenwiderruf, Generation, Rolle und Gerät, identischer
  Wiederholungsaufruf, konkurrierende Vorschauen, unklarer Schreibausgang und
  Aufräumen nach fehlgeschlagenem Engine-Start, Standardaktivierung/Opt-out,
  vollständiger berechtigter Katalog samt Schemas, echter Systemstatus und
  abgewiesene Geräte-/Projekt-/Code-/unbekannte Werkzeuge.
- `tests/test_sandbox.py` und `tests/test_native_pipes.py`: echte Kernelprüfung des
  einzelnen Werkzeugports; andere Aufgaben-/API-/Datenbankports bleiben gesperrt.
  Nur verbundene Stream-Paare sind zulässig. Fremde benannte/abstrakte Sockets sind
  vor und nach `fork`, Schließen und Shutdown nicht erreichbar; ein Paar wird
  auch nach Bind/Listen nicht zum von außen erreichbaren Listener.
- `tests/test_native_tools_live.py`: explizite isolierte Modellqualifikation,
  mit normalen Nutzerprompts ohne Skillnamen, echter Vorschauübernahme und frischem Lauf.
  Benötigt die `LUMEN_LIVE_MODEL_*`- und `LUMEN_LIVE_ENGINE_BIN`-Testparameter.
  `LUMEN_LIVE_PROVIDER_CONFIG` kann die ausdrücklich freigegebene bestehende
  Anbieterkonfiguration ausschließlich für den synthetischen Testprozess übergeben.
  Optional wählt `LUMEN_LIVE_NATIVE_MODEL=opencode/<Modell>` explizit ein
  OpenCode-Modell für die synthetische Prüfung; es gibt keinen automatischen Fallback.
- Browser: deutsche/englische Vorschau, Aufklappen des bisherigen Inhalts,
  Übernahme und Rücklesen derselben ID mit Revision 2 und geändertem Inhalt.

`tests/test_account_assistant_context.py` ergänzt kontoweite RLS-/Freigabeprüfungen,
geteilte Quellen mit privaten Suchkandidaten, Empfängererweiterung vor/nach einer
Vorschau und Zugriffsentzug vor Freigabe oder Wiederverwendung von Quellenbelegen.
Für den Account-Kandidaten wurden Backend-/Browserprüfungen durchgeführt;
eine neue externe Modellinferenz gehört nicht zu diesem Nachweis.

## Historische native Abnahme vom 08.10.2026

Die folgenden Modell-, Cache- und Testzahlen beziehen sich auf den damaligen
opt-in Quellstand vor der Account-Umstellung.

Mit OpenCode 1.18.34 und der vorhandenen Ollama-Cloud-Verbindung
`ollama/deepseek-v4.1-flash` bestand der Live-Test in 15,47 Sekunden auf Landlock
ABI 10. Beide Läufe luden den Skill erfolgreich über das native Werkzeug.
Der erste Lauf las die bestätigte Reisepräferenz und erstellte die Korrektur
„Bus → Zug“ für genau ihre bestehende ID. Bis zur Vorschauübernahme blieb die
Erinnerung unverändert. Ein neuer Engine-Prozess und eine neue Sitzung lasen
anschließend „Zug“; es blieb genau eine Erinnerung. Zugang und private
Engine-Profile wurden am Laufende entfernt. Ausschließlich synthetische Daten
wurden verwendet; die produktive Anbieterkonfiguration wurde nur gelesen.

Die Engine meldete im Korrekturlauf 1.536 und 2.048 gelesene Cache-Token, im
Abruflauf 1.398 und 1.974. Der erste Modellschritt beider Läufe meldete jeweils
null Cache-Token. Belegt ist damit Cache-Nutzung innerhalb der Läufe, keine
Wiederverwendung zwischen unabhängigen Läufen.

Dieser Nachweis gilt für den geprüften Ablauf und diese Modellkonfiguration.
Das lokale `Qwen3 4B Instruct Awq` übersprang den Skill auch bei ausdrücklicher
Aufforderung und bleibt unqualifiziert. Die zusätzlich geprüften kostenlosen
OpenCode-Modelle verweigerten den Zugriff mit HTTP 403. Es gibt keinen
automatischen Modellwechsel und keine Modellfähigkeiten simulierende Sonderlösung.

233 Regressionstests bestanden, 15 opt-in Fälle übersprungen; der echte
DeepSeek-Test wurde separat ausgeführt und bestand ebenfalls. Build, Ruff und
die Browserprüfung bestanden. Das unabhängige Code-Review gab den opt-in Quellstand
einschließlich der nativen Prozess-Pipes nach behobenen Findings frei; eine
Produktivinstallation ist damit nicht erfolgt. Lokale Belege:
`.runtime/native-memory-tests-final.log`, `.runtime/native-memory-deepseek-live.log`,
`.runtime/native-memory-ipc.log`,
`.runtime/native-memory-browser.log`, `.runtime/native-memory-preview-de.png`
und `.runtime/native-memory-applied-en.png`.

## Verwendete native Schnittstellen

- [OpenCode Agent Skills](https://opencode.ai/docs/skills/)
- [OpenCode MCP-Server](https://opencode.ai/docs/mcp-servers/)
- [OpenCode Server-API](https://opencode.ai/docs/server/)
- [Skill-Werkzeug der gepinnten Version 1.18.34](https://github.com/anomalyco/opencode/blob/v1.18.34/packages/opencode/src/tool/skill.ts)
- [Landlock: Netzwerk- und Unix-Socket-Isolation](https://docs.kernel.org/userspace-api/landlock.html)

Kein Modelltraining, keine selbstgeschriebenen Skills durch das Modell, kein
eigener KV-Cache und keine automatische Ausweitung auf andere Apps oder Rechte.

## Verwendung der serverseitigen Bedeutungssuche

`memory_retrieval.documents()` führt KI-Suchen nach freigegebenen Notizen und
bestätigten Erinnerungen zusammen. `assistant_tools.lumen_notes_search` und
`lumen_memory_list` verwenden sie über native Werkzeuge, MCP-Serverkatalog und
mobile Aufträge. Der strukturierte Worker-Recall verwendet denselben Adapter,
wie auch `/bridge/knowledge-context` für gekoppelte Desktops. Leere Anfragen
blättern ohne Bedeutungsbewertung. Bestehende Geräte-/Bereichsrechte gelten.

Normale Suchfelder in Notizlisten (`/api/documents`), die Suche über alle Apps
(`/api/search`: Chat & Meet, Notes, Gedächtnis, Drive, E-Mail, Kalender, Projekte und Aufgaben) und Projekt-/Ressourcenlisten
(`project_collections.py`) bleiben Textsuche. Der Dienst fügt keine semantische Datei-/Projektindexierung
hinzu. Die lokale Offline-Suche des Desktops verwendet weiterhin dessen eigenen
Suchprozess; sie wird durch diesen Serverdienst nicht umgestellt.

Die gemeinsame Suche verwendet für die neuen Bereiche den vorhandenen
Ressourcen-Suchweg `project_sources::matching`. Sie durchsucht gespeicherte
Mail-Betreffzeilen und Adressen, gespeicherte Kalendertexte, Projektnamen und
-notizen sowie Inbox-Aufgabentitel, Projektaufgaben und sichtbare Aufträge.
Mailtexte und extern gespeicherte Inbox-Aufgabentexte werden dabei nicht geladen;
es gibt keinen Anbieterabruf oder neuen Index. Zeitfilter beziehen sich auf den
Zeitstempel der vorhandenen Metadatensuche (bei Mail auf das erste Speichern,
sonst auf die letzte Änderung). Die vorhandenen Zeilenrechte gelten vor jeder
Ausgabe; archivierte Projekte und Aufgaben, gelöschte Termine und widerrufene
Mailkonten werden ausgelassen. Aufträge passieren zusätzlich denselben Leser
mit Quellen- und App-Rechten wie ihre Detailansicht; interne Hintergrundaufträge
bleiben wie in der Aufgabenliste ausgeblendet.

`lumen_notes_search` benutzt auf seiner ersten nicht leeren Suchseite denselben
Ressourcen-Suchweg. Die zusätzlichen Treffer erscheinen nur bei einem privaten
Ziel und mit den bestehenden Bereichs-/Geräterechten. Ihre `kind`- und
Eltern-IDs führen zu den bestehenden Lesewerkzeugen und Web-Detailansichten.
Der Agent verwendet dabei wieder `lumen_memory::Ranking`: Schon passende Teile
einer mehrteiligen Anfrage oder verwandte Wortformen liefern Treffer, die besten
zuerst. Je Bereichsgruppe (Projekte/Projektaufgaben, Inbox, Aufträge) werden die
neuesten 5000 lesbaren Einträge mit bis zu 20.000 Textzeichen (bei Projektaufgaben
zuzüglich Projektname) bewertet und danach
höchstens zehn Treffer mit kurzen Ausschnitten ausgegeben. Die Browsersuche
behält ihren wörtlichen Filter über alle Suchwörter und die Reihenfolge nach Datum.
Ressourcentreffer werden nicht als Notes-Quellen gebunden; Inbox-Inhalte bleiben wie bei den bestehenden Lesewerkzeugen
fremde Inhalte. `offset` zählt weiterhin nur Notizen; die Bedeutungssuche für
Notizen und Gedächtnis bleibt erhalten. Es gibt kein zusätzliches Werkzeug.
