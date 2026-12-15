# Lumen Code: Bausteinläufe auf dem Server

Dieser Quellvertrag gehört zum Ausbau der Desktop-/Server-Parität. Er ist kein
Nachweis einer Veröffentlichung; kombinierte UI-Abnahme, Staging und Produktion
haben getrennte Freigaben und Belege.

Gespeicherte v2-Bausteine behalten ihre Daten, IDs und Laufstände.
Neue v3-Pläne verwenden dieselbe Code-Sammlung und `code_block_runs`. Die additive
Migration `116_code_v3.sql` ergänzt ausschließlich private Auslöserkonfigurationen.
Bestehende Speicher-/ACL-Kompatibilität wird nicht zu einem neuen Produktmodell.

## Eingaben und Ausführung

Ein v3-Start enthält einen typisierten JSON-Wert in `manual.config`: Text, eine
ausdrücklich ausgewählte Kontextreferenz, eingefügte Nachricht oder Termindaten
oder ein Lumen-Projekt mit seiner Collectionrevision. Nachricht/Termin sind
eingefügte Daten; sie behaupten keine Live-Inbox-/Kalenderverbindung. Quellen
verwenden den gemeinsamen `ContextRef` und `context.read`, einschließlich dessen
begrenztem Office-/PDF-Leser und ausdrücklich ausgewählten Gesprächsbeiträgen.
Es gibt keine lokale Pfad-, Ordnernamen- oder Netzwerkinterpretation.

Projektquellen enthalten nur Projektbasis und Aufgabenstatus-Metadaten. Sie lesen
keine angehängten Materialien oder Aufgabennotizen implizit. Collectionrevision,
`project.changed`-Cursor und eine sortierte Signatur aus Aufgabe/Art/Erledigtstatus/
letztem Auftragsstatus bleiben getrennte Belege. Eine nichtleere aktive Aufgabenmenge
ist `completed`, wenn alle manuellen Aufgaben erledigt und alle anderen Aufgaben
zuletzt abgeschlossen sind; sonst `open`. So werden auch Worker-Abschlüsse ohne
zusätzliches Projektänderungsereignis erkannt. Eigene Ergebnisaktionen aktualisieren
nur ihre bekannten Änderungen, damit sie ihren Auslöser nicht selbst wiederholen.

AND/OR/NOT, mehrere Wege, KI-Prüfung, Textfilter, begrenzte Wiederholungen und Warten
arbeiten mit gespeicherten Kontexten. Ein Übergang sperrt Entry vor Run, prüft
Planrevision und aktuelle Quellenrechte und speichert seinen Checkpoint. KI ist
ein eigener werkzeugloser `text_transform`-Auftrag. Ein wartender Elternauftrag
belegt keinen Workerplatz. Auch die echte `rerun_of`-Kette eines KI-Kindes wird vor
dem Modell erneut gegen ursprünglichen Lauf, Abbruch, Plan und Quellen geprüft.

Testläufe lesen Quellen und führen KI wirklich aus, legen aber keine Ergebnisdatei,
Notiz, Aufgabe oder Benachrichtigung an. Echte Ergebnisaktionen verwenden einen
stabilen Schlüssel aus Run, Baustein und verschachtelter Iteration. Wiederholung
und Fortsetzen erzeugen damit keine zweite Ausgabe derselben Iteration.
Notes-Ausgaben sind standardmäßig nicht für weitere KI-Nutzung freigegeben.
Schreibziele behalten ihre bestehenden Rollen- und Empfängerkreisprüfungen.

Manuelle v3-Läufe gehen nach Schließen des Browsers serverseitig weiter. Pausieren,
Fortsetzen, Bestätigen und Abbrechen verwenden die aktuelle Runrevision. Eine
menschliche Bestätigung wird niemals durch ein Gesprächswerkzeug erteilt. Fehler
bleiben mit Ursache gespeichert. Alte Fassungen werden nicht unter neuen Plänen
fortgesetzt; ausdrückliches Abbrechen erhält ihre bisherigen Ergebnisse.

## Starts, Bearbeiten und Grenzen

Automatische Starts sind Zeitpläne sowie Änderungen genau einer ausgewählten
Drive-Versionsfamilie oder eines ausgewählten Projekts. Ein Dateiereignis friert
Familie, konkrete neue Datei-ID, Version und SHA ein. Rechte am Original und am
aktuellen Kopf werden erneut geprüft. Es gibt keine Namens-/Ordner-Wildcards oder
automatische Erweiterung auf andere Dateien. Wiederholte Uhrzeiten eines
Intervalls unterscheiden ihre UTC-Instants; Kalenderstarts behalten die vorhandene
einmalige Wall-Time-Semantik und ihre ausdrücklich gewählte IANA-Zeitzone.

Weitere Ereignisstarts der Bausteine (Ordner, Notes, Nachricht, Termin und der
authentifizierte Dienst-Eingang) beschreibt [mobile-code-events.md](mobile-code-events.md).
Ein Start durch ein **externes Ereignis**, nach dem Lumen über eine Remote-MCP-Verbindung
handeln soll, gehört nicht zu den Bausteinen, sondern zu den KI-Routinen: Nur sie erhalten
Hintergrundfreigaben. Vertrag: [remote-mcp.md](remote-mcp.md), Abschnitt „Externes
Ereignis als Start einer KI-Routine“.

Aktivieren verlangt einen erfolgreichen Test genau des gespeicherten Plans und
der Entryrevision sowie aktuelle Quellen-/Aktionsrechte und geschlossene offene
Läufe. Speichern pausiert Starts und laufende Schritte, invalidiert den Test und
aktiviert nichts. Ein expliziter Bearbeitungsbeginn kann mit
`PATCH /api/code-library/:id/block-trigger` und
`{revision,trigger_revision,enabled:false,pause_runs:true}` atomar alle laufenden
oder bestätigungspflichtigen Läufe pausieren. Modellaufträge werden dabei nicht
still abgebrochen. Normales Deaktivieren pausiert nur automatische Läufe.

Die Trigger-API nutzt getrennte Entry-/Triggerrevisionen. `block_trigger_enabled`
in Sammlung und Detail ist `null` für manuelle/alte Einträge, sonst der aktuelle
Aktiv-/Pausiertzustand; der letzte Durchlaufstatus bleibt separat. Die Laufanzeige
liefert fünf neueste Ergebnisse **und alle offenen Läufe**, damit ältere Arbeit
weiter erreichbar und ausdrücklich abschließbar bleibt.

Grenzen: 60 Bausteine, drei verschachtelte Steuerungsebenen, 20 nichtleere Zeilen
je Wiederholung, 8.000 Zeichen je Zeile und 120.000 Zeichen gesammelte Ausgabe.
Höchstens 1.000 tatsächliche Bausteinausführungen je Lauf bleiben einschließlich
Retries gespeichert; es gibt keine zusätzliche 20-KI-Schritte-Grenze. Warten ist
auf 3.600 Sekunden je Schritt begrenzt und speichert die Frist ohne Schlafen in
einem Worker/SQL-Lock. Pro Konto dürfen zehn Läufe offen sein, pro Automation ein automatischer Lauf.
Ein automatischer KI-Schritt verwendet das KI-Budget des Kontos: die Token (verbrauchte Textmenge, auch aus dem
Zwischenspeicher gelesene), die automatisch gestartete Modellaufträge in den letzten 24 Stunden verbrauchten. Standard
480 Millionen Token, das sind 96 Läufe zu höchstens 5 Millionen Token, der Grenze für einen Lauf (Betreiber:
`LUMEN_AUTOMATIC_MODEL_TOKENS`, Obergrenze `LUMEN_AUTOMATIC_MODEL_TOKENS_MAX`, ab Werk 512 solche Läufe). Ein
Lauf zählt, was er verbrauchte, mindestens 20 000 Token (ein Schritt mit Werkzeugen); ein noch nicht beendeter Lauf
hält 5 Millionen Token zurück, bis er endet, damit gleichzeitig begonnene Läufe das Budget nicht gemeinsam überziehen.
Ein Lauf beginnt nur, solange etwas vom Budget frei ist; der letzte darf zu Ende laufen. Manuelle Aufträge, einfache
Erinnerungen und modellfreie Routineberichte verbrauchen nichts.
Text, Benachrichtigungen und andere Schritte ohne Modell laufen auch bei ausgeschöpftem
Budget weiter, soweit sie kein noch ausstehendes KI-Ergebnis brauchen. Das Kontolimit
steht unter Routinen → KI-Budget. Erreicht eine Kette interner
Änderungen ihren auslösenden Ablauf erneut, pausiert Lumen diesen Ablauf. Bei
sechs unabhängigen Ereignisstarts in fünf Minuten wartet nur der betroffene Auslöser. KI-Aufträge nutzen weiterhin die vorhandene Kontowarteschlange.

Der Dispatcher bearbeitet begrenzte faire Batches. Er überspringt bereits
gesperrte Entries und Runs, statt fremde Läufe dahinter anzuhalten. Fehler werden
unter den gehaltenen Sperren gespeichert; außerhalb notwendige Fehlerbehandlung
ist zusätzlich an die beobachtete Revision gebunden. Eine verspätete Fehlermeldung
überschreibt dadurch keinen neu aktivierten oder fortgesetzten Zustand.

## Gesprächswerkzeuge und gepaarte MCP-Clients

Discovery erfolgt mit **`lumen_code_list`** im Gespräch bzw.
**`lumen_server_code_list`** am gepaarten MCP. Deren additive `capabilities`-Antwort
enthält auch bei leerer Sammlung den gemeinsamen Katalog, bedingungsfähige Felder,
Operatoren, aktuelle Kontextreferenzschema, gültige Sourceconfig-Beispiele,
Bausteinkonfigurationen und Grenzen. `condition_fields_by_source` bezeichnet
Laufzeitfelder, keine erlaubten Sourceconfig-Schlüssel. Ein Sourceconfig-Beispiel
wird für `manual.config` als JSON-String serialisiert.

Lesen, Entwurf speichern, Test/live starten, Pause/Fortsetzen/Abbrechen und
Aktivieren/Deaktivieren rufen dieselben API-Handler auf. Entwurfserstellung verwendet
eine kontogebundene stabile Request-ID; Bearbeiten erfordert CAS und pausiert.
Gesprächswerkzeuge kehren nach Start sofort zurück und sollen ihren Elternauftrag
beenden, damit ein wartendes KI-Kind danach ausgeführt werden kann. Frühere
Werkzeugantworten bleiben an aktuelle Zugriffe gebunden. Nur aufgezeichnete eigene
CAS-Nachfolger können frühere Planlesestände desselben Auftrags ablösen; fremde
Änderungen erlauben das nicht, und Originalbelege werden nicht umgeschrieben.

Gepaarte Clients benötigen Tasks und die konkret betroffenen Notiz-/Datei-/Projekt-/
Benachrichtigungsrechte. Läufe und Aktivierungen behalten ihre auslösende Geräte-ID,
damit ein späterer Entzug vor weiteren Schritten wirkt. Diese Erweiterung gibt
keinen mobilen Schreibeditor frei; dort bleiben unbekannte Werkzeuge/Wege gesperrt.

## Beschreiben und als Entwurf übernehmen

Der Vorschlagweg verwendet den gemeinsamen v3-Katalog mit gültigem Formatbeispiel.
`GET /api/code-library/:entry/block-proposal/:task?revision=N` liefert direkt einen
geprüften `{version:3,nodes}`-Plan, keinen Wrapper. Task-Namespace, Eigentümer,
Abschluss und ursprüngliche Entryrevision müssen passen. Quellen und Projektziele
werden auch aus strukturell gültigen Modellantworten nicht übernommen; der Nutzer
wählt sie erneut ausdrücklich. Das Lesen speichert oder startet nichts.

Ungültige Antworten bleiben Fehler und ersetzen keinen Entwurf. V2-Vorschläge
bekommen weiterhin ausschließlich ihren bisherigen Katalog und behalten ihren
bestehenden Übernahmeweg. Die ungenutzte serverseitige `LATER`-Liste wurde nach
Caller-Census entfernt; sie bezeichnet implementierte v3-Fähigkeiten nicht weiter
als Zukunftsfunktionen und behauptet keine Live-Nachrichten-/Terminverbindung.
