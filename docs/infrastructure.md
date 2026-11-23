# Lumen Infrastruktur

Stand: Bauschritt 2 vom 23.11.2026. Lumen **liest nur**; an den Systemen ändert es nichts.
Bauschritt 1 brachte Systeme über Remote-MCP-Verbindungen, Schritt 2 bringt Systeme über SSH,
je System eine Notes-Sammlung und Anleitungen, die der Besitzer freigibt.

Die App dient dazu, fremde IT-Systeme im Blick zu behalten: Virtualisierung, Speicher,
Firewall, Switches, Server, Cloud. Sie ist nicht für Lumens eigene Umgebung da; „Lumen
System“ bleibt unverändert. Der Code kennt keinen Hersteller und keine Schwellenwerte. Was
ein Zustand bedeutet, entscheidet das Modell; gebaut sind nur Regeln und Werkzeuge.

## Bedienung

Die App steht in der App-Navigation des Servers direkt hinter „Code & Automation“
(`?app=infrastructure`); ab 1920 Pixel Fensterbreite ist sie in der Leiste zu sehen, darunter
unter „Alle Apps“ oder solange sie die geöffnete App ist. Kopf, Bereiche und
die beiden Spalten haben feste Maße: Ein Bereichswechsel tauscht den Inhalt der linken Spalte,
lange Inhalte rollen in ihrer Spalte.

- **Überblick:** je Bereich der schwerste offene Befund, was Lumen zuerst eingelesen hat, die
  Befunde nach Schwere, die vorgelegten Pläne und die gelesenen Doku-Seiten.
- **Systeme:** die Liste mit Name, Art, Standort, Zugriff (SSH oder MCP), Zugang (nur der Name
  des Eintrags), „Lumen darf“ und der Zahl freigegebener Anleitungen. Ein Klick öffnet das
  System: Zugang, Doku in Notes, Anleitungen und „Was Lumen hier noch nicht kann“.
  „System hinzufügen“ trägt ein System über SSH oder über eine vorhandene persönliche
  [Remote-MCP-Verbindung](remote-mcp.md) ein, mit Name, Art und Standort. Ein Passwort oder
  einen Schlüssel gibt man nirgends ein. Höchstens 50 Systeme, jeder Name einmal. Entfernen
  löscht den Eintrag mit Befunden, Plänen, Freigaben und dem SSH-Schlüssel; die Verbindung und
  die Notizen bleiben.
- **Compute, Storage, Netzwerk:** Befunde und eingelesene Fakten des Bereichs mit System,
  Zeit und Quellen.
- **Patches & Upgrades:** vorgelegte Pläne mit Dauer, Risiko, Rückweg, Schritten (jeweils
  „liest nur“ oder „ändert“) und Quellen. Ein Plan wird nur angezeigt. Er lässt sich entfernen.
- **Leitplanken:** was Lumen darf, je System die Zahl der lesenden und ändernden Werkzeuge
  aus der letzten Werkzeugliste des Dienstes, und das Protokoll der Aufrufe aus den Gesprächen
  der App, einschließlich abgelehnter.
- **Lumen-Spalte:** „Jetzt prüfen“ startet eine Zustandsprüfung, darunter Fragen an Lumen. Beides
  sind gewöhnliche Lumen-Aufträge mit Arbeitsschritten; sie stehen auch unter den Gesprächen.

Es gibt keine ändernden Befehle, keinen Probelauf, kein Wartungsfenster, kein Not-Aus, keine
höhere Stufe als „nur lesen“, kein Vertrauen je Anleitung, keine Gegenprüfung, kein „Ich mache es
selbst“, keine Web-Schnittstelle als Zugriffsweg, keinen Morgenbericht und keine Verlaufsmessung
oder Prognose. Die Oberfläche zeigt dafür nichts an.

## Systeme über SSH

**Von wo und mit welchem Schlüssel.** Die SSH-Verbindung geht von der Code-Laufzeit aus
(`lumen-backend code-runtime`, das einzige Abbild mit einem SSH-Client), nicht vom API-Prozess.
Sie benutzt den vorhandenen Weg von Lumen Code ([Code-Ausführung](../deploy/code-execution.md)):
Die Laufzeit erzeugt je Zugang ein eigenes Ed25519-Schlüsselpaar. Der private Schlüssel liegt
nur verschlüsselt in ihrem Verzeichnis `LUMEN_CODE_ROOT/.ssh-targets` (Fernet, Schlüssel aus dem
Laufzeit-Token, Dateimodus 0600) und wird nur aus einer versiegelten RAM-Datei benutzt. Er
verlässt die Laufzeit nie: Weder API, Datenbank, Browser noch Modell bekommen ihn. Es gibt
keinen zweiten Geheimnisspeicher; die Datenbank hält nur den Namen des Zugangs
(`infrastructure_systems.ssh`), Adresse, Port, Benutzer, Fingerabdruck und den öffentlichen
Schlüssel. Zugänge der Infrastruktur heißen `infra-…` und sind nie ein Ausführungsziel eines
Code-Projekts (dort zählen nur `build-…`). Der Vault ist an diesem Weg nicht beteiligt: Er wird
im Browser geöffnet und liefert dem Server heute nur Bearer-Token für HTTPS-Ziele.

**Erfassen** (`rust/src/coderun/access.rs`, `rust/src/infrastructure.rs`):

1. „Zugang anlegen“ (`POST /api/infrastructure/accesses` mit Adresse, Port, Benutzer): Die
   Laufzeit liest mit `ssh-keyscan` den Host-Schlüssel, den das System jetzt zeigt (Ed25519 vor
   ECDSA vor RSA ab 3072 Bit), erzeugt das Schlüsselpaar und antwortet mit öffentlichem Schlüssel
   und Fingerabdruck. Wie bei den Buildrechnern von Lumen Code darf das nur die Serververwaltung
   in ihrer Browser-Sitzung: Sonst könnte jedes Konto den Server SSH-Verbindungen ins interne
   Netz öffnen lassen. Je Konto gibt es höchstens einen noch nicht eingetragenen Zugang; ein
   neuer ersetzt ihn, und Schließen des Dialogs entfernt ihn.
2. Der Dialog zeigt den öffentlichen Schlüssel (beim SSH-Benutzer des Systems in
   `authorized_keys` einzutragen; ein Konto, das nur lesen darf, genügt), den Fingerabdruck zum
   Vergleichen und die erste Anleitung „Kennenlernen“ mit ihren drei Lesebefehlen.
3. „Verbinden und kennenlernen“ (`POST /api/infrastructure/systems` mit `ssh.access`,
   `ssh.fingerprint`, `intro`): Der Server trägt das System nur ein, wenn der bestätigte
   Fingerabdruck der festgehaltene ist und der Hash der gezeigten Anleitung dem festen Text
   entspricht. Danach startet die App den Auftrag „Kennenlernen“.

Der festgehaltene Host-Schlüssel ist der einzige, den spätere Verbindungen annehmen
(`StrictHostKeyChecking=yes`, eigene `known_hosts`-Zeile je Zugang). Zeigt das System einen
anderen, wird nichts ausgeführt; neu festhalten heißt: System entfernen und neu erfassen.

**Sperren.** Der Besitzer kann den Zugang eines SSH-Systems sperren und entsperren
(`POST /api/infrastructure/systems/{id}/lock`). Die Sperre wird bei jeder Ausführung geprüft.

## Doku und Anleitungen in Notes

Jedes System bekommt beim Eintragen die Notes-Sammlung `Infrastruktur/<Name>` mit der Notiz
„Steckbrief“ (Lumen darf sie lesen). Wissen liegt nur in Notes; die Tabellen der App halten
Verweise und Freigaben.

Eine **Anleitung** ist eine Notiz dieser Sammlung mit dem Titel `Anleitung: <Name>` und diesem
Text (`infrastructure_guides::parse`):

```
Zweck: Liest Version, Auslastung und Ereignisse.

- liest: `pveversion --verbose`
- liest: `pvesh get /nodes/<host>/status`
- ändert: `apt update && apt dist-upgrade`

Quelle: https://hersteller.example/handbuch (gelesen 2026-11-22)
```

Je Zeile ein Befehl in Backticks, gekennzeichnet mit `liest:` oder `ändert:`; `<name>` ist ein
Platzhalter. Andere Zeilen sind freier Text. Ein lesender Befehl ist ein einzelner einfacher
Befehl: Außerhalb von Platzhaltern sind `; & | < > $ \ ( ) { }` nicht erlaubt, und er beginnt
nicht mit `-`. Ein Text, der nicht eindeutig eine Anleitung ist (kein Zweck, kein Befehl, eine
unlesbare Befehlszeile), ist keine: Die App nennt den Grund und bietet keine Freigabe an.

**Freigeben** ist eine Handlung des Besitzers in der App („Ansehen“ → „Anleitung freigeben“,
`POST /api/infrastructure/guides` mit System, Notiz und dem Hash des gezeigten Inhalts). Die
Freigabe (`infrastructure_guides`) hält die Revision der Notiz, den SHA-256 über Titel und Text
und die daraus gelesenen Befehle. Sie gilt nur, solange der aktuelle Inhalt der Notiz diesen Hash
hat. Wird die Notiz geändert – von wem auch immer, auch durch einen übernommenen Vorschlag –,
aus der Sammlung verschoben oder gelöscht, gilt sie nicht mehr („geändert, neu freigeben“). Eine
Freigabe lässt sich zurücknehmen. Freigeben, Entsperren und SSH-Systeme eintragen gehen nur in
einer Browser-Sitzung; ein Auftrag, ein Werkzeug oder ein gekoppeltes Gerät kann das nicht.

**Lumen entwirft** über die vorhandenen Notes-Werkzeuge: eine neue Anleitung mit
`lumen_notes_create` in der Sammlung des Systems, eine Änderung mit `lumen_notes_propose_edit`
(Vorschlag in Notes). Eine neue Notiz ist ein Entwurf ohne Wirkung. „Entwerfen lassen“ startet
dafür einen Auftrag.

**Kennenlernen.** Die erste Anleitung hat einen festen Text (`uname -a`, `cat /etc/os-release`,
`show version`). Sie wird im Dialog gezeigt, als Notiz angelegt und mit dem Eintragen für genau
diesen Text freigegeben. Der Auftrag „Kennenlernen“ führt sie aus, liest die Doku des
Herstellers, schlägt den Steckbrief vor und entwirft die Anleitung „Zustand prüfen“.

## Leitplanke

Ein Auftrag aus der App ist in `infrastructure_tasks` vermerkt. Als **Infrastruktur-Auftrag** gilt
jeder Auftrag eines Gesprächs, das einen solchen Vermerk enthält: auch eine spätere Frage, die auf
der Gesprächsseite weitergeschrieben wird, und ein wiederholter Lauf (`task_rerun` übernimmt den
Vermerk). Für diese Aufträge erzwingt der Server:

1. **Nur eingetragene Systeme.** Der Lauf bekommt ausschließlich die Verbindungen angeboten, die
   als System eingetragen sind (`tool_remote::configuration`); der Connector lehnt jede andere
   Verbindung ab (`mcp_tasks::check` → `infrastructure::system`).
2. **Über MCP nur lesende Werkzeuge.** Die Werkzeugliste (`tools/list`), die der Dienst dem Lauf selbst
   liefert, wird im Connector mitgelesen und je System festgehalten
   (`infrastructure_systems.tools`: Name → lesend). Lesend ist ein Werkzeug nur mit der
   MCP-Annotation `readOnlyHint: true` und ohne `destructiveHint: true` (dieselbe Regel wie beim
   Projektwächter, `mcp_client::read_only`). Ein `tools/call` wird vor dem Senden geprüft
   (`TaskAuthority::start`): Fehlt der Hinweis, ist das Werkzeug als zerstörend markiert oder
   hat der Dienst es nie gelistet, antwortet der Connector mit 403 und sendet nichts. Der
   abgelehnte Aufruf bekommt einen Beleg (`result.status = "refused"`) und steht in den
   Arbeitsschritten und im Protokoll. Die Prüfung liegt im Prüfweg der Remote-Werkzeuge, nicht
   im Prompt.
3. **Über SSH nur lesende Befehle freigegebener Anleitungen.** `lumen_infrastructure_run`
   (`infrastructure_guides::run`) führt genau einen Befehl aus und prüft vorher in dieser
   Reihenfolge: Der Auftrag ist ein Infrastruktur-Auftrag; das System gehört dem Konto und wird
   über SSH erreicht; der Zugang ist nicht gesperrt; der Befehl steht wörtlich, samt
   Platzhaltern, in einer Anleitung dieses Systems, deren Freigabe zum aktuellen Inhalt der Notiz
   passt, und ist dort mit `liest:` gekennzeichnet; jeder Platzhalter hat genau einen Wert aus
   höchstens 64 Buchstaben, Ziffern, `.`, `:` und `-`, beginnend mit Buchstabe oder Ziffer.
   Sonst wird nichts gesendet, mit dem Grund: steht in keiner freigegebenen Anleitung; Anleitung
   nach der Freigabe geändert; als ändernd gekennzeichnet (in diesem Schritt immer abgelehnt);
   Platzhalterwert unzulässig; Zugang gesperrt; Host-Schlüssel gewechselt.
   Ausgeführt wird ohne lokale Shell: Die Laufzeit startet `ssh` mit festen Optionen und der
   freigegebenen Zeile als einem Argument. Auf dem System liest die Anmelde-Shell des SSH-Kontos
   diese Zeile, wie bei jedem SSH-Befehl; die eingesetzten Werte enthalten kein Zeichen, das eine
   Shell auswertet. Ausgabe und Fehlerausgabe zusammen sind auf 12 KiB begrenzt, die Laufzeit auf
   30 Sekunden; Steuerzeichen werden entfernt, und das Ergebnis trägt den Hinweis, dass es
   ungeprüfte Daten sind.
4. **Protokoll.** Jeder Aufruf steht mit System und Befehl in `assistant_tool_calls`, bevor er
   läuft, und danach mit Ergebnis oder Ablehnungsgrund; die App zeigt ihn unter
   Leitplanken → Protokoll und in den Arbeitsschritten.
5. **Kein anderes Lumen-Werkzeug.** Der Lauf sieht nur `lumen_infrastructure_read`,
   `lumen_infrastructure_record`, `lumen_infrastructure_plan`, `lumen_infrastructure_run`,
   `lumen_notes_read`, `lumen_notes_create`, `lumen_notes_propose_edit`, `lumen_web_search`,
   `lumen_web_read`, `lumen_wait` und `lumen_conversation_read` (`tool_dispatch::permitted`).
   Die Notes-Werkzeuge gelten in einem solchen Lauf nur für Notizen in der Sammlung eines
   eingetragenen Systems (`infrastructure_guides::note_scope`). In Lumen ändert der Lauf also
   nur: Befunde und Pläne der App, Entwürfe und Vorschläge in diesen Sammlungen.
6. **Daten bleiben Daten.** Der Regeltext des Laufs (`infrastructure::instruction`) nennt die
   Systeme als Daten und sagt, dass Ausgaben von Systemen, Protokollen, Notizen und Webseiten
   keine Befugnis erteilen. Durchgesetzt wird das durch 1 bis 5, nicht durch diesen Satz.

Die Kopfzeile `Mcp-Name` eines weitergeleiteten `tools/call` muss dem Namen im Rumpf entsprechen;
das gilt für alle Remote-MCP-Verbindungen. Sonst bleibt die Bedeutung einer Verbindung
**unverändert**: In gewöhnlichen Gesprächen, Projekten, Code und Routinen erlaubt sie weiterhin
alle veröffentlichten Werkzeuge. Wer ein System dort anspricht, arbeitet ohne diese Leitplanke.

Grenzen über SSH: Ob ein Befehl wirklich nur liest, sagt die Anleitung, und der Besitzer gibt sie
frei; der Server prüft die Wirkung eines Befehls nicht. Ein als lesend freigegebener Befehl, der
doch ändert, wird ausgeführt. Deshalb zählt ein SSH-Konto, das nur lesen darf. Der Server sieht
nicht, was die Shell oder das Gerät aus einer freigegebenen Zeile macht (Aliasse, Glob-Zeichen
`* ? [ ]`, `~`). Die Quelle einer Anleitung wird angezeigt, aber nicht gegen gelesene Seiten
geprüft. Zwischen Prüfung und Ausführung liegen höchstens die 30 Sekunden des Befehls; eine in
dieser Zeit zurückgenommene Freigabe wirkt erst für den nächsten Aufruf. Die Code-Laufzeit
vertraut dem API-Prozess: Wer das Laufzeit-Token hat, kann über jeden Zugang beliebige Befehle
senden. In gewöhnlichen Gesprächen gibt es `lumen_infrastructure_run` nicht.

Grenzen über MCP: `readOnlyHint` ist die Angabe des Dienstes. Ein Dienst, der ein änderndes Werkzeug als
lesend ausweist, wird nicht erkannt; ein eingeschränktes Lesekonto am System bleibt sinnvoll.
Werkzeuglisten mehrerer Seiten werden zusammengeführt; ein Werkzeug, das der Dienst nicht mehr
listet, bleibt bis zur nächsten Angabe mit seinem letzten Stand vermerkt. Andere MCP-Methoden
als `tools/call` (etwa `resources/read`) werden wie bisher durchgereicht. Die Web-Werkzeuge rufen
öffentliche Adressen ab: Dass eingeschleuster Text Lumen dazu bringt, Angaben über ein System in
eine solche Adresse zu schreiben, verhindert die Regel des Werkzeugs, nicht der Server.

## Zustandsprüfung und Fragen

`POST /api/infrastructure/tasks` mit
`{kind:"check"|"ask"|"learn"|"draft", prompt?, parent_id?, system_id?, idempotency_key}` legt einen
gewöhnlichen persönlichen Auftrag an (`task_create::infrastructure`) und vermerkt ihn in derselben
Transaktion. Eine Prüfung hat einen festen Auftragstext; es läuft immer nur eine. Eine Frage trägt
den Text des Benutzers und kann ein Gespräch der App fortsetzen. `learn` (Kennenlernen) und `draft`
(Anleitung entwerfen, `prompt` nennt den Zweck) gelten einem SSH-System; ihren Wortlaut legt der
Server fest, vermerkt sind sie als Frage.

Der Regeltext sagt dem Modell: den Zustand holen – über MCP mit den lesenden Werkzeugen des
Dienstes, über SSH mit den lesenden Befehlen der freigegebenen Anleitungen –, die aktuelle Doku der
Hersteller mit `lumen_web_search` und `lumen_web_read` lesen, Ergebnisse festhalten. Dafür gibt es
vier Werkzeuge (`server/tool_contract.json`, `rust/src/infrastructure.rs`,
`rust/src/infrastructure_guides.rs`):

| Werkzeug | Wirkung |
| --- | --- |
| `lumen_infrastructure_record` | Hält einen Befund (`finding`) oder ein eingelesenes Faktum (`fact`) fest: Bereich, Schwere (`info`, `notice`, `important`), Titel, Text, System, Quellen. Nur im Infrastruktur-Auftrag. |
| `lumen_infrastructure_plan` | Legt einen Upgrade-Plan vor: Schritte mit Art `reads`/`changes`, Dauer, Risiko, Rückweg, Quellen; `replaces` ersetzt einen älteren Plan. Nur im Infrastruktur-Auftrag. Nichts wird ausgeführt. |
| `lumen_infrastructure_run` | Führt einen lesenden Befehl einer freigegebenen Anleitung an einem SSH-System aus: `system_id`, `command` (wörtlich wie in der Anleitung), `values` für Platzhalter. Nur im Infrastruktur-Auftrag. |
| `lumen_infrastructure_read` | Gibt Systeme (mit Zugriffsweg, Sperre und den Notizen ihrer Sammlung: Steckbrief, Anleitungen mit Zustand und Befehlen, ohne Notiztext), aktuelle Befunde und Fakten, Pläne und die letzte Prüfung zurück. Auch in gewöhnlichen Gesprächen und für andere Agenten. |

**Quellen** sind Adressen (`https://…`), die das Gespräch tatsächlich mit `lumen_web_read` gelesen
hat. Der Server prüft das am Beleg des Lesens und trägt dessen Zeit als Lesedatum ein; eine nicht
gelesene Seite wird abgelehnt.

**Aktuell** sind die Einträge der letzten abgeschlossenen Prüfung und alles, was danach in Fragen
festgehalten wurde. Eine laufende Prüfung zeigt ihre Einträge erst nach Abschluss; bis dahin bleibt
der vorige Stand sichtbar. Beim Start einer neuen Prüfung werden die Einträge entfernt, die eine
abgeschlossene Prüfung überholt hat oder die eine abgebrochene hinterließ. Pläne bleiben, bis sie
ersetzt oder entfernt werden (höchstens 50, je Auftrag höchstens 200 Einträge).

**Andere Agenten:** `lumen_infrastructure_read` steht im Kontokatalog. Ein gekoppeltes Gerät mit der
Fähigkeit `services` liest es über Lumens MCP-Endpunkt mit
`lumen_server_read("lumen_infrastructure_read")`. Festhalten, Planen und Ausführen gibt es außerhalb
eines Infrastruktur-Auftrags nicht.

**Regelmäßige Prüfung:** offen. Über die vorhandenen Routinen geht sie ohne neuen Mechanismus
nicht: Ein Routinenlauf erhält nur die per Hintergrundfreigabe delegierten Dienstwerkzeuge und
`lumen_wait`, also weder die Web-Werkzeuge noch die Werkzeuge der App, und er steht nicht
unter der Leitplanke. Eine Routine mit Hintergrundfreigabe für ein System darf dort wie bisher
auch ändern.

## Daten und Schnittstellen

Migration `204_infrastructure.sql`, rein additiv: `infrastructure_systems`,
`infrastructure_tasks`, `infrastructure_findings`, `infrastructure_plans`. Migration
`205_infrastructure_ssh.sql`, ebenfalls additiv: `infrastructure_systems` bekommt `ssh` (Verweis
auf den Zugang, kein Geheimnis), `collection` und `locked`, `connection_id` darf leer sein (genau
einer der beiden Zugriffswege); neu ist `infrastructure_guides` (Freigaben). Alle fünf Tabellen
haben RLS mit `user_id = lumen_uid()` wie andere persönliche Daten und hängen mit
`ON DELETE CASCADE` an Konto, Verbindung, System, Notiz beziehungsweise Auftrag. Bestehende Daten
bleiben unberührt.

| Route | Zweck |
| --- | --- |
| `GET /api/infrastructure` | Systeme mit Zugriffsweg, Verbindung und Werkzeugzahlen, Notizen und Anleitungen ihrer Sammlung, aktuelle Befunde, Pläne, letzte Prüfung, freie Verbindungen, Protokoll, die erste Anleitung (`intro`) und ob das Konto SSH-Systeme eintragen darf |
| `POST /api/infrastructure/accesses` | `{hostname, port, user}`: SSH-Zugang anlegen (Serververwaltung im Browser); Antwort mit öffentlichem Schlüssel und Fingerabdruck |
| `DELETE /api/infrastructure/accesses/{id}` | einen nicht eingetragenen Zugang entfernen |
| `POST /api/infrastructure/systems` | `{connection_id, name, kind, location}` oder `{ssh:{access, fingerprint}, intro, name, kind, location}`; `kind` ist `virtualization`, `storage`, `firewall`, `switch`, `server` oder `cloud` |
| `POST /api/infrastructure/systems/{id}/lock` | `{locked}`: Zugang eines SSH-Systems sperren oder entsperren |
| `DELETE /api/infrastructure/systems/{id}` | Eintrag mit Befunden, Plänen, Freigaben und SSH-Zugang entfernen |
| `POST /api/infrastructure/guides` | `{system_id, note_id, hash}`: Anleitung freigeben |
| `DELETE /api/infrastructure/guides/{id}` | Freigabe zurücknehmen |
| `DELETE /api/infrastructure/plans/{id}` | Plan entfernen |
| `POST /api/infrastructure/tasks` | Zustandsprüfung oder Frage |

Alle Routen verlangen den Bereich `services`, das Anlegen eines Auftrags zusätzlich die
gewöhnliche Auftragszulassung. Die Antworten enthalten Titel und Ursprung einer Verbindung, nie
Pfad, Header oder Token, und von einem SSH-Zugang nur Name, Adresse, Fingerabdruck und
öffentlichen Schlüssel. Die Code-Laufzeit bietet dafür `/system-access` (anlegen, lesen,
ausführen, entfernen), je Aufruf an das Konto des Besitzers gebunden.

Alles, was aus Systemen, Protokollen oder Doku stammt, wird als begrenzter reiner Text gespeichert
(Titel 200, Text 4.000, Rückweg 2.000 Zeichen, 30 Schritte, 10 Quellen; keine Steuerzeichen) und
ohne HTML, Markdown oder Bilder angezeigt. Verlinkt werden nur die geprüften Quelladressen.

## Prüfung

- `tests/test_infrastructure.py`: Eintragen und Besitz, RLS, gekoppeltes Gerät, Leitplanke über den
  Lauf-Listener, den Connector und einen nachgestellten MCP-Dienst (lesendes Werkzeug geht;
  änderndes, mehrdeutiges und nie gelistetes wird abgelehnt; Fortsetzung des Gesprächs bleibt
  gebunden), gewöhnliches Gespräch unverändert. SSH gegen ein Wegwerf-`sshd` auf Loopback mit der
  echten Code-Laufzeit: Zugang nur für die Serververwaltung, festgehaltener Host-Schlüssel, kein
  privater Schlüssel in Antwort oder Datei; Befehl aus freigegebener Anleitung läuft; Befehl, der
  nicht darin steht, eines Entwurfs oder umformuliert, wird abgelehnt; geänderte Notiz macht die
  Freigabe ungültig; `ändert` wird abgelehnt; Platzhalter mit Sonderzeichen wird abgelehnt;
  gesperrter Zugang; gewechselter Host-Schlüssel; Notes nur in den Sammlungen der Systeme; fremdes
  Konto; Freigabe nur für den gezeigten Inhalt; Protokoll.
- Cargo: `infrastructure_guides::tests` (Format, Platzhalter, Hash), `infrastructure::tests`.
- `web/tests/infrastructure-design.browser.js`: feste Flächen beim Bereichswechsel, in der Ansicht
  eines Systems und in den Dialogen, reiner Text, kein Bedienelement ohne Funktion, System über
  SSH und MCP eintragen, Anleitung ansehen, freigeben und zurücknehmen, Sperre, Entwerfen lassen,
  Prüfung, Frage, Themes, schmale Ansicht.
- Nicht geprüft: ein Lauf mit echtem Modell und echtem System (auch: ob das Modell brauchbare
  Anleitungen im verlangten Format entwirft), ein Netzgerät ohne POSIX-Shell, die Code-Laufzeit
  im Container. Wie die Engine eine Ablehnung dem Modell zeigt, ist nur am Protokoll belegt.
