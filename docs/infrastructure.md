# Lumen Infrastruktur

Stand: Bauschritt 1 vom 21.11.2026. In diesem Schritt **liest Lumen nur**; an den Systemen
ändert es nichts.

Die App dient dazu, fremde IT-Systeme im Blick zu behalten: Virtualisierung, Speicher,
Firewall, Switches, Server, Cloud. Sie ist nicht für Lumens eigene Umgebung da; „Lumen
System“ bleibt unverändert. Der Code kennt keinen Hersteller und keine Schwellenwerte. Was
ein Zustand bedeutet, entscheidet das Modell; gebaut sind nur Regeln und Werkzeuge.

## Bedienung

Die App steht in der App-Navigation des Servers (`?app=infrastructure`). Kopf, Bereiche und
die beiden Spalten haben feste Maße: Ein Bereichswechsel tauscht den Inhalt der linken Spalte,
lange Inhalte rollen in ihrer Spalte.

- **Überblick:** je Bereich der schwerste offene Befund, was Lumen zuerst eingelesen hat, die
  Befunde nach Schwere, die vorgelegten Pläne und die gelesenen Doku-Seiten.
- **Systeme:** „System hinzufügen“ trägt eine vorhandene persönliche
  [Remote-MCP-Verbindung](remote-mcp.md) mit Name, Art und Standort ein. Zugangsdaten gibt
  es hier nicht; sie bleiben, wo sie sind (Einstellungen → Dienstzugänge). Jede Verbindung
  kann einmal eingetragen sein, höchstens 50 Systeme. Entfernen löscht den Eintrag mit seinen
  Befunden und Plänen; die Verbindung bleibt.
- **Compute, Storage, Netzwerk:** Befunde und eingelesene Fakten des Bereichs mit System,
  Zeit und Quellen.
- **Patches & Upgrades:** vorgelegte Pläne mit Dauer, Risiko, Rückweg, Schritten (jeweils
  „liest nur“ oder „ändert“) und Quellen. Ein Plan wird nur angezeigt. Er lässt sich entfernen.
- **Leitplanken:** was Lumen darf, je System die Zahl der lesenden und ändernden Werkzeuge
  aus der letzten Werkzeugliste des Dienstes, und das Protokoll der Aufrufe aus den Gesprächen
  der App, einschließlich abgelehnter.
- **Lumen-Spalte:** „Jetzt prüfen“ startet eine Zustandsprüfung, darunter Fragen an Lumen. Beides
  sind gewöhnliche Lumen-Aufträge mit Arbeitsschritten; sie stehen auch unter den Gesprächen.

Es gibt in diesem Schritt keinen Probelauf, keine Freigabe, kein Wartungsfenster, kein Ausführen,
kein Not-Aus, keine höhere Stufe als „nur lesen“, keine Anbindung ohne MCP und keine
Verlaufsmessung oder Prognose. Die Oberfläche zeigt dafür nichts an.

## Leitplanke

Ein Auftrag aus der App ist in `infrastructure_tasks` vermerkt. Als **Infrastruktur-Auftrag** gilt
jeder Auftrag eines Gesprächs, das einen solchen Vermerk enthält: auch eine spätere Frage, die auf
der Gesprächsseite weitergeschrieben wird, und ein wiederholter Lauf (`task_rerun` übernimmt den
Vermerk). Für diese Aufträge erzwingt der Server:

1. **Nur eingetragene Systeme.** Der Lauf bekommt ausschließlich die Verbindungen angeboten, die
   als System eingetragen sind (`tool_remote::configuration`); der Connector lehnt jede andere
   Verbindung ab (`mcp_tasks::check` → `infrastructure::system`).
2. **Nur lesende Werkzeuge.** Die Werkzeugliste (`tools/list`), die der Dienst dem Lauf selbst
   liefert, wird im Connector mitgelesen und je System festgehalten
   (`infrastructure_systems.tools`: Name → lesend). Lesend ist ein Werkzeug nur mit der
   MCP-Annotation `readOnlyHint: true` und ohne `destructiveHint: true` (dieselbe Regel wie beim
   Projektwächter, `mcp_client::read_only`). Ein `tools/call` wird vor dem Senden geprüft
   (`TaskAuthority::start`): Fehlt der Hinweis, ist das Werkzeug als zerstörend markiert oder
   hat der Dienst es nie gelistet, antwortet der Connector mit 403 und sendet nichts. Der
   abgelehnte Aufruf bekommt einen Beleg (`result.status = "refused"`) und steht in den
   Arbeitsschritten und im Protokoll. Die Prüfung liegt im Prüfweg der Remote-Werkzeuge, nicht
   im Prompt.
3. **Kein anderes Lumen-Werkzeug.** Der Lauf sieht nur `lumen_infrastructure_read`,
   `lumen_infrastructure_record`, `lumen_infrastructure_plan`, `lumen_web_search`,
   `lumen_web_read`, `lumen_wait` und `lumen_conversation_read` (`tool_dispatch::permitted`).
   Er kann also auch in Lumen nichts ändern außer Befunde und Pläne festhalten.
4. **Daten bleiben Daten.** Der Regeltext des Laufs (`infrastructure::instruction`) nennt die
   Systeme als Daten und sagt, dass Ausgaben von Systemen, Protokollen und Webseiten keine
   Befugnis erteilen. Durchgesetzt wird das durch 1 bis 3, nicht durch diesen Satz.

Die Kopfzeile `Mcp-Name` eines weitergeleiteten `tools/call` muss dem Namen im Rumpf entsprechen;
das gilt für alle Remote-MCP-Verbindungen. Sonst bleibt die Bedeutung einer Verbindung
**unverändert**: In gewöhnlichen Gesprächen, Projekten, Code und Routinen erlaubt sie weiterhin
alle veröffentlichten Werkzeuge. Wer ein System dort anspricht, arbeitet ohne diese Leitplanke.

Grenzen: `readOnlyHint` ist die Angabe des Dienstes. Ein Dienst, der ein änderndes Werkzeug als
lesend ausweist, wird nicht erkannt; ein eingeschränktes Lesekonto am System bleibt sinnvoll.
Werkzeuglisten mehrerer Seiten werden zusammengeführt; ein Werkzeug, das der Dienst nicht mehr
listet, bleibt bis zur nächsten Angabe mit seinem letzten Stand vermerkt. Andere MCP-Methoden
als `tools/call` (etwa `resources/read`) werden wie bisher durchgereicht. Die Web-Werkzeuge rufen
öffentliche Adressen ab: Dass eingeschleuster Text Lumen dazu bringt, Angaben über ein System in
eine solche Adresse zu schreiben, verhindert die Regel des Werkzeugs, nicht der Server.

## Zustandsprüfung und Fragen

`POST /api/infrastructure/tasks` mit `{kind:"check"|"ask", prompt?, parent_id?, idempotency_key}`
legt einen gewöhnlichen persönlichen Auftrag an (`task_create::infrastructure`) und vermerkt ihn in
derselben Transaktion. Eine Prüfung hat einen festen Auftragstext; es läuft immer nur eine. Eine
Frage trägt den Text des Benutzers und kann ein Gespräch der App fortsetzen.

Der Regeltext sagt dem Modell: den Zustand über die lesenden Werkzeuge der Systeme holen, die
aktuelle Doku der Hersteller mit `lumen_web_search` und `lumen_web_read` lesen, Ergebnisse
festhalten. Dafür gibt es drei Werkzeuge (`server/tool_contract.json`, `rust/src/infrastructure.rs`):

| Werkzeug | Wirkung |
| --- | --- |
| `lumen_infrastructure_record` | Hält einen Befund (`finding`) oder ein eingelesenes Faktum (`fact`) fest: Bereich, Schwere (`info`, `notice`, `important`), Titel, Text, System, Quellen. Nur im Infrastruktur-Auftrag. |
| `lumen_infrastructure_plan` | Legt einen Upgrade-Plan vor: Schritte mit Art `reads`/`changes`, Dauer, Risiko, Rückweg, Quellen; `replaces` ersetzt einen älteren Plan. Nur im Infrastruktur-Auftrag. Nichts wird ausgeführt. |
| `lumen_infrastructure_read` | Gibt Systeme, aktuelle Befunde und Fakten, Pläne und die letzte Prüfung zurück. Auch in gewöhnlichen Gesprächen und für andere Agenten. |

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
`lumen_server_read("lumen_infrastructure_read")`. Festhalten und Planen gibt es außerhalb eines
Infrastruktur-Auftrags nicht.

**Regelmäßige Prüfung:** offen. Über die vorhandenen Routinen geht sie ohne neuen Mechanismus
nicht: Ein Routinenlauf erhält nur die per Hintergrundfreigabe delegierten Dienstwerkzeuge und
`lumen_wait`, also weder die Web-Werkzeuge noch die drei Werkzeuge der App, und er steht nicht
unter der Leitplanke. Eine Routine mit Hintergrundfreigabe für ein System darf dort wie bisher
auch ändern.

## Daten und Schnittstellen

Migration `204_infrastructure.sql`, rein additiv: `infrastructure_systems`,
`infrastructure_tasks`, `infrastructure_findings`, `infrastructure_plans`. Alle vier haben RLS
mit `user_id = lumen_uid()` wie andere persönliche Daten und hängen mit `ON DELETE CASCADE` an
Konto, Verbindung beziehungsweise Auftrag. Bestehende Tabellen und Daten bleiben unberührt.

| Route | Zweck |
| --- | --- |
| `GET /api/infrastructure` | Systeme mit Verbindung und Werkzeugzahlen, aktuelle Befunde, Pläne, letzte Prüfung, freie Verbindungen, Protokoll |
| `POST /api/infrastructure/systems` | `{connection_id, name, kind, location}`; `kind` ist `virtualization`, `storage`, `firewall`, `switch`, `server` oder `cloud` |
| `DELETE /api/infrastructure/systems/{id}` | Eintrag mit seinen Befunden und Plänen entfernen |
| `DELETE /api/infrastructure/plans/{id}` | Plan entfernen |
| `POST /api/infrastructure/tasks` | Zustandsprüfung oder Frage |

Alle Routen verlangen den Bereich `services`, das Anlegen eines Auftrags zusätzlich die
gewöhnliche Auftragszulassung. Die Antworten enthalten Titel und Ursprung einer Verbindung, nie
Pfad, Header oder Token.

Alles, was aus Systemen, Protokollen oder Doku stammt, wird als begrenzter reiner Text gespeichert
(Titel 200, Text 4.000, Rückweg 2.000 Zeichen, 30 Schritte, 10 Quellen; keine Steuerzeichen) und
ohne HTML, Markdown oder Bilder angezeigt. Verlinkt werden nur die geprüften Quelladressen.

## Prüfung

- `tests/test_infrastructure.py`: Eintragen und Besitz, RLS, gekoppeltes Gerät, Leitplanke über den
  Lauf-Listener, den Connector und einen nachgestellten MCP-Dienst (lesendes Werkzeug geht;
  änderndes, mehrdeutiges und nie gelistetes wird abgelehnt; Fortsetzung des Gesprächs bleibt
  gebunden), gewöhnliches Gespräch unverändert.
- `web/tests/infrastructure-design.browser.js`: feste Flächen beim Bereichswechsel, reiner Text,
  kein Bedienelement ohne Funktion, System eintragen, Prüfung, Frage, Themes, schmale Ansicht.
- Nicht geprüft: ein Lauf mit echtem Modell und echtem Dienst. Wie die Engine eine Ablehnung (HTTP
  403 auf `tools/call`) dem Modell zeigt, ist nur am Protokoll, nicht mit der Engine belegt.
