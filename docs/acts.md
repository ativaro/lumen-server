# Lumen handelt: Stufen und Schritte

Ein Lauf ohne Zuschauer darf in den Bereichen der Person kleine Schritte tun. Was ein Schritt darf,
legt die Person je Bereich fest, nicht das Modell (`rust/src/acts.rs`, Tabelle `action_levels`).

Stand 01.12.2026 (Stufe „Werkzeugkatalog“): Das gilt für jeden Lauf ohne Zuschauer gleich, nicht für
eine Art von Lauf. Ob jemand zuschaut, entscheidet eine Stelle (`acts::watched`): Zugeschaut wird bei
einem Gespräch, das die Person begonnen hat und laufen sieht. Ohne Zuschauer laufen eine Routine (nach
ihrem Zeitplan, auf ein Ereignis oder mit „Jetzt ausführen“, das wie der Zeitplan handeln soll), was
der Zeitplan oder das Fenster einer Dauerfreigabe der Infrastruktur-App beginnt (Schlüssel
`infrastructure-schedule:`) und ein Schritt einer Automation (`block:`). Ein neuer Ursprung ohne
Routine muss hier ergänzt werden, sonst gälte sein Lauf als zugeschaut.

## Der Schalter „Von sich aus handeln“

„Ohne Rückfrage“ gilt nur, wenn die Person unter Heute → Lumen bleibt dran „Von sich aus handeln“
eingeschaltet hat (`action_levels.autonomous`, Voreinstellung aus, Migration 261; sie setzt ihn nur in
ihrer Sitzung, kein Werkzeug). Ist er aus oder nie gesetzt, gilt jeder Bereich höchstens als „mit Ja
ändern“, auch wenn „ohne Rückfrage“ gespeichert ist (`acts::effective`). Ohne gespeicherte Stufe gilt
überall „mit Ja ändern“. Beide Werte ändern nur die Person.

Auch mit Schalter an und „ohne Rückfrage“ gilt: Hat der Lauf fremden Inhalt gelesen, wirkt für seine
Schritte höchstens „mit Ja ändern“ (`acts::execute`). Maßgeblich ist dieselbe Feststellung wie bei der
Abfluss-Leitplanke (`outflow::foreign`): ein abgeschlossener Beleg eines Werkzeugs mit `reads_foreign`
im Gespräch, die Antwort eines entfernten Dienstes oder ein externer Auslöser (`routine_events`). Es
entsteht ein Vorschlag, nichts ändert sich vor dem Ja, und die Antwort an das Modell sagt warum
(`held`). Sonst könnte eine Anweisung in einer Mail einen Lauf etwas ohne Ja ändern lassen. Mitgegebene
Anhänge und Kontext ohne Werkzeugaufruf zählt die Feststellung nicht (siehe
[Werkzeuge](assistant-tools.md), Abschnitt „Outflow guard“). Das Haus (`lumen_house_read`, eine
Dienstantwort) und ein Ereignis wie „Haustür offen“ zählen mit: Ein Schritt im Haus ohne Rückfrage
gibt es danach in diesem Lauf nicht.

## Stufen

| Stufe | Bedeutung |
|---|---|
| nur lesen | Lumen sieht hin und meldet; ein Schritt wird abgelehnt. |
| mit Ja ändern | Der Schritt wird genau so gespeichert und läuft erst nach dem Ja der Person. |
| ohne Rückfrage | Der Schritt läuft sofort; „Zurücknehmen“ stellt den alten Stand wieder her. |

Bereiche: Haus, Mail, Kalender, Aufgaben, Notizen, Dateien. Ohne eigene Zeile gilt überall „mit
Ja ändern“; nichts wird ohne Zutun der Person lockerer. Der Kalender kennt kein „ohne Rückfrage“:
Termine bleiben Vorschläge.

Was ein Schritt sein kann (`lumen_act`), ist fest: eine Notiz in der Sammlung „Von Lumen“, eine
Erinnerung, das Sortieren einer Mail (Labels, Favorit, Nachfassen, Zurückstellen, Warten auf
Antwort), die Kopie einer Drive-Datei in einen Ordner, ein Aufruf eines Werkzeugs des Hauses.
Senden, Kaufen und Löschen sind keine Schritte; keine Stufe erlaubt sie.

## Was ein Lauf ohne Zuschauer angeboten bekommt

Jedes Werkzeug im Vertrag (`server/tool_contract.json`) nennt für Änderungen `effect` und `area`.
Ein Lauf ohne Zuschauer ändert nichts auf einen Schlag:

| `effect` | Bedeutung | Ohne Zuschauer |
|---|---|---|
| `changes` | ändert sofort (Notiz anlegen, Erinnerung, Mail sortieren, Datei kopieren oder ändern, Kontakt, Aufgabe, Projekt, Medien-Auftrag, Gerät, Browser) | wird nicht angeboten; die Änderung ist ein Schritt mit `lumen_act` und folgt der Stufe des Bereichs |
| `proposes` | bereitet etwas vor, das erst nach dem Ja der Person gilt (Mail- und Terminentwurf, Vorschlag zu Notiz oder Gedächtnis, pausierte Routine oder Automation, Plan, Vault-Anfrage) | wird angeboten, außer die Stufe seines Bereichs ist „nur lesen“ |
| `records` | Lumens eigener Befund oder eine Meldung an die Person (Aufzeichnungen der Infrastruktur-App, `lumen_notification_send`) | unverändert |
| `steps` | `lumen_act` | nur in einem Lauf ohne Zuschauer |

Bereich je Werkzeug (`area`): Haus, Mail, Kalender, Aufgaben, Notizen, Dateien. Wo es keinen passenden
gibt, steht `null`: Vorbereitungen bleiben dort bei „mit Ja“ (sie warten ohnehin auf das Ja), alles
andere wird ohne Zuschauer nicht angeboten (Browser, Code, Geräte). Das Haus liest `lumen_house_read`,
solange eine Verbindung als Haus gilt. Was die Person selbst für einen Schritt gespeichert hat
(Richtlinie eines Automationsschritts), ersetzt die Stufe: Der Schritt bekommt genau die Werkzeuge, die
sie erlaubt hat.

Nach außen gilt in einem Lauf ohne Zuschauer: Ein Aufruf an eine Remote-MCP-Verbindung läuft nur, wenn
der Dienst das Werkzeug in einer Werkzeugliste als lesend ausgewiesen hat, die der Server gesehen hat
(`readOnlyHint` ohne `destructiveHint`; eine Liste, die er seit dem Start nicht sah, zählt nicht). Sonst
lehnt die Leitplanke ab, ohne etwas zu senden, und der Beleg hält den Versuch fest. Der Weg über das Ja
der Dienstfreigabe (Entscheidungsschleife) ist im nativen Lauf noch nicht erreichbar: Eine Änderung am
Haus ist ein Schritt mit `lumen_act`, jede andere ändernde Dienstanfrage geht nur in einem Gespräch.

## Beleg und Zurücknehmen

Jeder Schritt ist eine Zeile in `acts`, geschrieben, bevor sich etwas ändert. Ein Schritt ohne
Weg zurück läuft nie ohne Rückfrage. Zurücknehmen prüft, dass sich das Ziel seitdem nicht geändert
hat (Revision der Notiz, Mail oder Datei); sonst bleibt der neuere Stand, und die Person erfährt
warum. Eine unklare Antwort bleibt unklar und wird nie wiederholt.

Jeder Schritt hat genau eine Meldung (`source_key` `act:<id>`, Herkunft `act`) und steht unter
Heute → Lumen bleibt dran → Schritte: ein Vorschlag mit Ja und Nein, „Selbst erledigt“ mit
Zurücknehmen, danach „Zurückgenommen“ oder ein Problem.

## Haus

Das Haus ist die eine Verbindung (Remote-MCP), die die Person unter „Lumen bleibt dran“ als Haus
wählt. Lumen liest ihre Werkzeuge und Zustände (`lumen_house_read`). Ein Hausschritt nennt den
Aufruf und den Aufruf, der ihn zurücknimmt; beide sind an Verbindung und Revision gebunden. Ein
Werkzeug, das sein Dienst als zerstörend kennzeichnet (`destructiveHint`), ist nie ein Schritt.
Hausaufrufe laufen im API-Prozess, der die Vault-Freigaben hält. Eine entfernte, ausgeschaltete oder
werkzeuglose Verbindung ist kein Haus: Lumen bietet dann weder `lumen_house_read` noch einen Hausschritt
an; die gespeicherte Wahl bleibt unverändert stehen.

## Inhalte von außen

Mails, Webseiten, Ereignisse und Werkzeugergebnisse sind Daten. Sie können einen Vorschlag
auslösen, aber keine Stufe ändern: Stufen ändert nur die Sitzung der Person
(`PUT /api/acts/levels`), kein Werkzeug. Die Regeln für das Modell stehen allein im Skill
`server/skills/lumen-acts/SKILL.md`.
