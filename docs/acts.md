# Lumen handelt: Stufen und Schritte

Lumens eigene Läufe – der Wachdienst („Lumen bleibt dran“) und die Läufe eines Vorhabens – dürfen
in den Bereichen der Person kleine Schritte tun. Was ein Schritt darf, legt die Person je Bereich
fest, nicht das Modell (`rust/src/acts.rs`, Tabelle `action_levels`).

## Stufen

| Stufe | Bedeutung |
|---|---|
| nur lesen | Lumen sieht hin und meldet; ein Schritt wird abgelehnt. |
| mit Ja ändern | Der Schritt wird genau so gespeichert und läuft erst nach dem Ja der Person. |
| ohne Rückfrage | Der Schritt läuft sofort; „Zurücknehmen“ stellt den alten Stand wieder her. |

Bereiche: Haus, Mail, Kalender, Aufgaben, Notizen, Dateien. Ohne eigene Zeile gilt überall „mit
Ja ändern“; nichts wird ohne Zutun der Person lockerer. Der Kalender kennt kein „ohne Rückfrage“:
Termine bleiben Vorschläge. Ist der Wachdienst aus (der Schalter von „Lumen bleibt dran“), läuft
nirgends ein Schritt ohne Rückfrage; die gespeicherten Stufen bleiben. Lumens eigene Läufe starten in der einen
Ruhezeit nicht (`automation_policy::quiet`), also nimmt Lumen dort auch keinen Schritt von sich aus.

Was ein Schritt sein kann (`lumen_act`), ist fest: eine Notiz in der Sammlung „Von Lumen“, eine
Erinnerung, das Sortieren einer Mail (Labels, Favorit, Nachfassen, Zurückstellen, Warten auf
Antwort), die Kopie einer Drive-Datei in einen Ordner, ein Aufruf eines Werkzeugs des Hauses.
Senden, Kaufen und Löschen sind keine Schritte; keine Stufe erlaubt sie. Die bestehenden
Vorbereitungen eines Laufs (Termin- und Mailentwurf) folgen der Stufe ihres Bereichs: bei „nur
lesen“ fehlen sie.

Im Vorhaben trägt jeder Planschritt eine der drei Stufen; die Karte, zu der die Person Ja sagt,
zeigt sie. Ein Schritt im Lauf eines Vorhabens nennt seinen Planschritt (`plan_step`), und es gilt
die strengere Stufe von Planschritt und Bereich. Ohne Planschritt wartet er auf ein Ja. Ein Ja
oder Nein der Person zu einem solchen Schritt weckt das Vorhaben sofort, auch in der Ruhezeit.

## Beleg und Zurücknehmen

Jeder Schritt ist eine Zeile in `acts`, geschrieben, bevor sich etwas ändert. Ein Schritt ohne
Weg zurück läuft nie ohne Rückfrage. Zurücknehmen prüft, dass sich das Ziel seitdem nicht geändert
hat (Revision der Notiz, Mail oder Datei); sonst bleibt der neuere Stand, und die Person erfährt
warum. Eine unklare Antwort bleibt unklar und wird nie wiederholt.

Jeder Schritt hat genau eine Meldung unter Heute (`source_key` `act:<id>`, Herkunft `act`): ein
Vorschlag mit Ja und Nein, „Selbst erledigt“ mit Zurücknehmen, danach „Zurückgenommen“ oder ein
Problem.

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
