# Lumen handelt: Stufen und Schritte

Ein Lauf ohne Zuschauer darf in den Bereichen der Person kleine Schritte tun. Was ein Schritt darf,
legt die Person je Bereich fest, nicht das Modell (`rust/src/acts.rs`, Tabelle `action_levels`).

Stand 01.12.2026 (Stufe „Werkzeugkatalog“): Das gilt für jeden Lauf ohne Zuschauer gleich, nicht für
eine Art von Lauf. Ob jemand zuschaut, steht einmal am Auftrag (`tasks.watched`, Voreinstellung
„schaut nicht zu“, Migration 261) und wird beim Anlegen geschrieben (`task_create::mark`), nirgends sonst
und nie an einem Schlüssel-Präfix: Zugeschaut wird nur bei dem, was die Person selbst in einer
angemeldeten Sitzung auslöst und laufen sieht (Nachricht im Gespräch über Web oder Handy-App, Frage im
Projektgespräch, die selbst getippte Frage in der Infrastruktur-App, Nachfrage in der Inbox, Code-Zug, eine
Mitteilung beantworten). Alles andere läuft ohne Zuschauer: Routinen (Zeitplan, Ereignis, Webhook, „Jetzt
ausführen“), jeder Knopf der Infrastruktur-App (Prüfen, Bestand aufnehmen, Patchen, Entwurf, Kennenlernen:
ihr Text steht fest im Server), Zeitplan und Fenster einer Dauerfreigabe, Schwellenverletzung, Ereignis
eines Systems und Bericht eines Störfalls, Schritte einer Automation, der Zeitplan eines Projekts und ein
gekoppeltes Gerät ohne Person. Eine Tabelle aller Wege steht in `tests/test_run_origins.py`; ein neuer Weg
bricht sie, bis er eingeordnet ist. Bestehende Aufträge lesen als „schaut nicht zu“.

Wiederholen erbt die Einordnung des Originals: Was niemand zuschaute, wird auch wiederholt ohne Zuschauer
(`task_rerun`, auch beim Projektlauf). Ein Folgezug der Person in einem Gespräch, das schon Fremdes
getragen hat (etwa eine gelesene Mail), ist dagegen ein zugeschauter Lauf wie jeder Chat: Sie hat neu
getippt und sieht ihn laufen; das Fremde im Verlauf ist ihr bekannt. Übernimmt der Besitzer per Folgezug
oder Wiederholen den Text eines Mitglieds, ist das seine eigene Handlung mit seinem Katalog.

**Desktop-Anwendung (Stand 01.12.2026, offene Entscheidung):** Der Server kann heute nicht unterscheiden, ob
die Person im Chat der Desktop-Anwendung tippt oder ein gekoppelter MCP-Client ohne Person (ein Modell auf
dem Rechner) einen Auftrag sendet. Beide benutzen denselben Gerätezugang, und `/bridge/tasks` hat als Sitzung
nur `Device::Paired` (`access.rs`, `begin_paired`); der MCP-Weg (`paired_tasks.rs`, Submit) baut dieselbe
Anfrage und ruft `task_create::create`. Ein Modell mit Shell könnte den Zugang auch selbst nehmen. Darum gilt
ein Auftrag über den Gerätezugang als „schaut nicht zu“: Gespräche der Desktop-Anwendung bekommen ohne
Zuschauer-Rolle `lumen_act` und Vorschläge statt der direkt ändernden Werkzeuge. Zugeschaut wird nur bei den
eigenen Sitzungen mit Anmeldung der Person: Browser, Handy-App und die App-Sitzung einer Desktop-Anwendung
(`Device::Desktop`, heute nur der App „projects“ für Aufträge). Nötig wäre eines davon: (a) die
Desktop-Anwendung sendet ihre Gesprächszüge mit ihrer App-Sitzung statt mit dem Gerätezugang, (b) beim Koppeln
entstehen zwei Zugänge, einer für den Chat der Person und einer für MCP-Clients, oder (c) jeder Zug trägt
einen Nachweis der Anwesenheit (etwa ein kurzlebiges Ticket aus der angemeldeten Oberfläche). Das ist eine
Entscheidung des Nutzers, weil sie die tägliche Benutzung der Desktop-Anwendung trifft.

`tasks.initiator_id` hält fest, wer den Auftrag ausgelöst hat. Weicht sie vom Besitzer ab, dessen Rechte der
Lauf benutzt (ein Mitglied, das im geteilten Bestand fragt), bekommt der Lauf nur, was beiden zusteht:
Werkzeuge des geteilten Bestands (`needs: infrastructure`, `members`) und `shared`, nichts Persönliches des
Besitzers und keine direkten Änderungen (`Tools.member`, `permitted`). Das ist der einzige Weg, auf dem eine
Person im Namen eines anderen einen Lauf auslöst (`infrastructure_shares::enter`); Projektgespräche und
-läufe gehören dem Mitglied selbst und stehen unter der Regel „andere lesen mit“ (`project_chat::shared`).
Ein Mitglied setzt nur eigene Gespräche fort, nicht die des Besitzers, und ihr Lauf liest keine Projekte des
Besitzers. Ist ein Mitglied gesetzt, wird es immer als Auslöser geschrieben, auch bei einem Knopf (`classify`).

## Der Schalter „Von sich aus handeln“

„Ohne Rückfrage“ gilt nur, wenn die Person unter Heute → Lumen bleibt dran „Von sich aus handeln“
eingeschaltet hat (`action_levels.autonomous`, Voreinstellung aus, Migration 261; sie setzt ihn nur in
ihrer Sitzung, kein Werkzeug). Ist er aus oder nie gesetzt, gilt jeder Bereich höchstens als „mit Ja
ändern“, auch wenn „ohne Rückfrage“ gespeichert ist (`acts::effective`). Ohne gespeicherte Stufe gilt
überall „mit Ja ändern“. Beide Werte ändern nur die Person.

Auch mit Schalter an und „ohne Rückfrage“ gilt: Hat der Lauf fremden Inhalt gelesen, wirkt für seine
Schritte höchstens „mit Ja ändern“ (`acts::execute`). Maßgeblich ist dieselbe Feststellung wie bei der
Abfluss-Leitplanke (`outflow::foreign`): ein abgeschlossener Beleg eines Werkzeugs mit `reads_foreign`
im Gespräch, die Antwort eines entfernten Dienstes oder ein externer Auslöser (`routine_events`), dazu
mitgegebene Anhänge und Quellen sowie jeder Lauf der Infrastruktur-App von Beginn an. Es gibt nur diese
eine Feststellung (siehe [Werkzeuge](assistant-tools.md), Abschnitt „Outflow guard“). Es
entsteht ein Vorschlag, nichts ändert sich vor dem Ja, und die Antwort an das Modell sagt warum
(`held`). Sonst könnte eine Anweisung in einer Mail einen Lauf etwas ohne Ja ändern lassen. Das Haus (`lumen_house_read`, eine
Dienstantwort) und ein Ereignis wie „Haustür offen“ zählen mit: Ein Schritt im Haus ohne Rückfrage
gibt es danach in diesem Lauf nicht.

Auch mit Schalter an und „ohne Rückfrage“ gilt zwei weitere Male eine Sperre in Läufen ohne Zuschauer:

- **Fremdes und Privates gelesen:** Hat der Lauf Privates der Person gelesen (ein abgeschlossener Beleg eines
  Werkzeugs mit `reads_private`, eine mitgegebene Quelle) **und** Fremdes (`acts::exposed`), ruft er keinen
  Remote- oder delegierten Dienst mehr auf, auch kein als lesend ausgewiesenes Werkzeug; am Lesezugang
  nimmt `lumen_infrastructure_run` nur Zeilen, die wörtlich in einer freigegebenen Aufgabe stehen;
  `lumen_infrastructure_measure` richtet keinen Messwert mehr ein (Schwellen bleiben Vorschläge); die drei
  Anfragen nach Zugangsdaten (`credentials`) werden nicht mehr angeboten. Die Antwort sagt warum. Wo ein
  Lauf nichts Privates gelesen hat (eine Routine mit ihrem Dienst, eine Systemprüfung), bleibt alles wie bisher.
- **Automatische Übernahme von Notizvorschlägen** am Ende des Laufs (`proposal_decision::finish`, Regel
  `edit_notes` der Sammlung) folgt derselben Regel wie ein Schritt: ohne Zuschauer nur bei „ohne Rückfrage“
  im Bereich Notizen, Schalter an und nichts Fremdes gelesen; sonst bleibt es ein Vorschlag.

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
| `sets_up` | richtet etwas ein, das der Server danach dauerhaft von sich aus tut (`lumen_infrastructure_measure`) | angeboten, aber nach Privatem und Fremdem geschlossen (s. o.) |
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
