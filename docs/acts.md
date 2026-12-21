# Lumen handelt: Stufen und Schritte

Ein Lauf ohne Zuschauer darf in den Bereichen der Person kleine Schritte tun. Was ein Schritt darf,
legt die Person je Bereich fest, nicht das Modell (`rust/src/acts.rs`, Tabelle `action_levels`).
Der eigene Rechner der Person ist kein Bereich und kein Schritt: Für ihn gilt nur sein Schalter und das
Tor in [Befehle ausführen](../deploy/code-execution.md), Abschnitt „Am Rechner der Person“.

Stand 01.12.2026 (Stufe „Werkzeugkatalog“): Das gilt für jeden Lauf ohne Zuschauer gleich, nicht für
eine Art von Lauf. Ob jemand zuschaut, steht einmal am Auftrag (`tasks.watched`, Voreinstellung
„schaut nicht zu“, Migration 261) und wird beim Anlegen geschrieben (`task_create::mark`), nirgends sonst
und nie an einem Schlüssel-Präfix: Zugeschaut wird nur bei dem, was die Person selbst in einer
angemeldeten Sitzung auslöst und laufen sieht (Nachricht im Gespräch über Web oder Handy-App, Frage im
Projektgespräch, die selbst getippte Frage in der Infrastruktur-App, Nachfrage in der Inbox, Code-Zug, eine
Mitteilung beantworten; in der Desktop-Anwendung nur mit ihrem zweiten Schlüssel, siehe unten). Alles andere läuft ohne Zuschauer: Routinen (Zeitplan, Ereignis, Webhook, „Jetzt
ausführen“), jeder Knopf der Infrastruktur-App (Prüfen, Bestand aufnehmen, Patchen, Entwurf, Kennenlernen:
ihr Text steht fest im Server), Zeitplan und Fenster einer Dauerfreigabe, Schwellenverletzung, Ereignis
eines Systems und Bericht eines Störfalls, Schritte einer Automation, der Zeitplan eines Projekts und ein
gekoppeltes Gerät ohne Person. Eine Tabelle aller Wege steht in `tests/test_run_origins.py`; ein neuer Weg
bricht sie, bis er eingeordnet ist. Bestehende Aufträge lesen als „schaut nicht zu“.

Wiederholen erbt die Einordnung des Originals: Was niemand zuschaute, wird auch wiederholt ohne Zuschauer
(`task_rerun`). Ein Folgezug der Person in einem Gespräch, das schon Fremdes
getragen hat (etwa eine gelesene Mail), ist dagegen ein zugeschauter Lauf wie jeder Chat: Sie hat neu
getippt und sieht ihn laufen; das Fremde im Verlauf ist ihr bekannt. Übernimmt der Besitzer per Folgezug
oder Wiederholen den Text eines Mitglieds, ist das seine eigene Handlung mit seinem Katalog.

**Desktop-Anwendung (Stand 01.12.2026, Migration 263):** Die Person tippt im Gespräch der Desktop-Anwendung,
und ein gekoppelter Rechner kann zugleich Programme tragen (ein MCP-Client, die lokale Engine), die mit demselben
Gerätezugang einen Auftrag senden. Der Gerätezugang (`devices.token_hash`) gibt darum nie „schaut zu“: Ein
Auftrag über ihn gilt als gekoppeltes Gerät ohne Person (`Device::Paired`, `access.rs`, `begin_paired`) und
bekommt ohne Zuschauer die ändernden Werkzeuge nach der Stufe ihres Bereichs und Vorschläge. Für das Gespräch der
Person gibt es einen **zweiten Schlüssel** desselben Geräts (`devices.seat_hash`, nur der Hash wird gespeichert):

- **Entstehen:** nur beim Koppeln oder Neukoppeln, das die Person im Browser (oder am Handy) gestartet hat und
  dessen Code die Desktop-Anwendung vorzeigt (`auth_pairing::approve`, einzige Schreibstelle; die Anfrage trägt
  `seat: true`, die Vorschau meldet `seat_v1`). Neukoppeln ersetzt den Schlüssel, ein Neukoppeln ohne Wunsch
  (eine ältere Anwendung) löscht ihn. Er ist aus dem Gerätezugang nicht abzuleiten: weder `session-ticket`,
  `exchange` und `renew` (sie stellen nur Cookie-Sitzungen aus) noch ein anderer Weg des Gerätezugangs
  erzeugen, erneuern oder lesen ihn (`tests/test_desktop_seat.py`).
- **Annehmen:** dort, wo ein Auftrag angelegt wird (`POST /bridge/tasks`, `Database::begin_seat`; die Prüfung des
  Modells des Auftrags in `provider_models::available` öffnet eigene Transaktionen mit denselben Headern und nimmt
  den Schlüssel darum ebenfalls), und beim Ticket einer App-Sitzung (`POST /bridge/apps/session-ticket`, siehe unten).
  Der Dienst der Desktop-Anwendung sendet den Auftrag und das Ticket mit dem Schlüssel; antwortet der Server darauf
  mit irgendeinem 401 (der Schlüssel wurde durch ein Neukoppeln ersetzt, oder der Server kennt keine Schlüssel), sendet
  er dieselbe Anfrage einmal mit dem Gerätezugang allein. Ein widerrufenes Gerät bekommt so zweimal 401 und nichts
  weiter; jede andere Antwort, auch ein Fehler, bleibt die Antwort auf den Schlüssel. Ein 401 kommt vor jeder Wirkung
  der Route, die Wiederholung legt also nichts doppelt an.
  Jeder andere Weg, auch MCP (`paired_tasks.rs` ruft `create_by_program`), Dateien, Synchronisierung, Lesen,
  Stopp und `session-renew`, nimmt ihn nicht an (401). Verlauf, Ergebnis und Stopp des Gesprächs gehen
  mit dem Gerätezugang. Der Schlüssel gibt dieselben Rechte wie der Gerätezugang, höchstens die der Person
  im Browser; er dient allein der Unterscheidung, und das Gerät widerruft ihn mit sich (`revoked`).
- **Erlaubnisse:** Die Erlaubnis der Person (ebenso ihr Ablehnen eines Vorschlags und ihr Zurücknehmen) nimmt eine
  Gerätesitzung nur mit dem Schlüssel an (`RequestTransaction::person_key`, an einer Stelle geprüft:
  `task_approvals::needs_key`; `tests/test_run_origins.py` zählt die Aufrufer, ein neuer Weg bricht sie). Mit dem
  Gerätezugang allein, auch durch eine damit ausgestellte App-Sitzung, antwortet der Server mit 403 und dem Text
  „Eine Erlaubnis gilt nur mit dem Schlüssel der Person …“ samt Weg zum Neuverbinden, auch wenn die Person die
  Fähigkeit für das Gerät freigegeben hat. Das gilt für
  - die Brücke: `POST /bridge/tasks/{id}/approvals/{proposal|call|tool}/{id}` (Vorschlag, Dienstaufruf oder einmalige Werkzeugfreigabe eines Auftrags),
  - die Fenster der Desktop-Anwendung (`Device::Desktop`): Vorschläge der Code-App (`POST /api/proposals/{id}/approve`,
    `DELETE /api/proposals/{id}`, `POST /api/proposals/{id}/undo`), das Freigeben eines Mailentwurfs zum Versand
    (`POST /api/inbox/drafts/{id}/approve`) und das Genehmigen einer Kalenderänderung
    (`POST /api/calendar/proposals/{id}/approve`), beides in der Inbox-App, und im Chatfenster das Erlauben
    einer gehaltenen Änderung von Lumen sowie ihr Zurücknehmen (`POST /api/acts/{id}/decision`, `…/undo` für einen Schritt, `POST /api/acts/decision` und `/api/acts/undo` für eine Karte; siehe unten).

  Lesen und gewöhnliches Bearbeiten in den Fenstern bleibt, ebenso alles, was nichts freigibt: Entwurf ablehnen,
  wiederherstellen oder den Versand abbrechen, Kalenderänderung ablehnen. Bestehende Freigaben bleiben stehen und
  wirken erst mit dem Schlüssel; das Lesen der wartenden Bestätigungen geht weiter mit dem Gerätezugang. Die
  Desktop-Anwendung sendet ihre Bestätigungen über den Dienst mit dem Schlüssel, und ihre Fenster holen Sitzungen mit
  ihm. Davor galt: Ein Programm mit nur dem Gerätezugang konnte einen ungeschauten Auftrag anlegen und dessen
  Vorschläge selbst bestätigen, oder sich eine App-Sitzung holen und mit ihr Vorschläge bestätigen, Entwürfe zum
  Versand freigeben und Kalenderänderungen genehmigen. Die übrigen Bestätigungen (Dienstaufrufe, Infrastruktur-Pläne,
  Mitteilungen) liegen in Bereichen, die eine App-Sitzung nie hat: Sie bekommt genau den Bereich ihrer App
  (`desktop_area`). Ausnahme sind die Schritte nach Stufe („Änderung von Lumen“, `/api/acts`): Das Chatfenster zeigt sie
  unter der Nachricht des Laufs und beantwortet sie (Erlauben, Nicht jetzt, Zurücknehmen) mit dem Recht `tasks`, das sein
  Gerät hält (`Scope::Held` in `acts::begin_steps`, `acts::decide`, `acts_house::begin`), nicht mit einem eigenen Bereich der Sitzung. Die Sitzung bleibt die des Chats allein
  (`/api/me` sagt `chat`, denn der ausgelieferte Desktop schließt das Fenster bei mehr); das Gerät wird bei jeder Anfrage
  gelesen, ein genommenes Recht endet es sofort. Auch das Wecken des Gesprächs nach ihrer Antwort (`acts::woken`) läuft in
  dieser Sitzung. Eine Datei nimmt das Fenster nur zurück, wenn das Gerät auch `drive` (bei Photos `photos`) hält, wie das
  Handy (`file_upload::mobile_lock`). Die Stufen selbst (`/api/acts/levels`) bleiben der Person im Browser und am Handy,
  das Fenster einer anderen App liest und entscheidet hier nichts. **Das ist ein bewusster, kleiner Übergangs-Sonderfall
  der Sitzungsklasse des Chatfensters (kein Lauf-Weg, keine Frist, keine Werkzeugliste); er entfällt, sobald jeder Desktop
  Rechte des Geräts in der Sitzung trägt.** Bewusst nicht erfasst bleiben die Freigaben aus dem Tresor (`vault_use::approve`,
  `mcp_vault::approve`, Bereich `vault_sync`): Ihr Rumpf trägt das entschlüsselte Geheimnis des Tresors, das ein
  Programm mit dem Gerätezugang allein nicht hat.
- **Ohne Schlüssel sagt der Lauf es selbst (Migration 265):** `task_create::mark` schreibt bei einem Auftrag, den die
  Person in ihrer Desktop-Anwendung tippt und dabei den Schlüssel hätte zeigen können und nicht gezeigt hat, zusätzlich
  `tasks.device_key_missing`: bei einer Brückenroute, die den Schlüssel anbietet und nur den Gerätezugang eines
  Desktops ohne Schlüssel sah (`begin_seat` setzt dann `lumen.seat` auf `off`, mit dem Schlüssel auf `on`), und bei einer App-Sitzung, die ohne
  ihn ausgestellt wurde. Bei Programmen nicht: MCP (`create_by_program`), das Wiederholen und Projektfragen über die
  Brücke (`begin_device`) und jede andere Route ohne Schlüsselangebot setzen nichts, denn dort fehlte kein Schlüssel
  (`tests/test_desktop_seat_reason.py`). Die Kommandozeile `task` sendet an dieselbe Route wie das Gespräch
  (`POST /bridge/tasks`) und nur den Gerätezugang. Hat der Desktop einen Schlüssel, sendet das Gespräch ihn immer;
  der Gerätezugang allein ist dann ein Programm, und sein Lauf gilt nicht als „Schlüssel fehlt“. Hat der Desktop
  noch keinen, kann der Server beide nicht unterscheiden, und auch der Lauf der Kommandozeile bekommt den Hinweis.
  Das ändert nur die Begründung im Lauf, keine Rechte. Ein
  änderndes Werkzeug (`effect: changes`) folgt in einem solchen Lauf wie in jedem Lauf ohne Zuschauer der Stufe seines
  Bereichs. Den Grund und den Weg („Dieses Gespräch läuft ohne den Schlüssel der Person: Ihre Desktop-Anwendung ist
  noch nicht neu verbunden …, Einstellungen → Server & Verbindung → Verbindung trennen, dann im Server unter Geräte
  ‚Verbindung wiederherstellen‘“) nennen die Regeln, die ein Lauf ohne Zuschauer bekommt (`acts::KEY_MISSING`), damit
  das Modell es der Person sagen kann. Andere Läufe ohne Zuschauer (Routine, Ereignis, MCP) bekommen diesen Satz nicht.
  **Was die Code-App ohne Schlüssel noch kann:** Ihre Fenster arbeiten, und der Code-Zug liest, plant und bearbeitet
  mit den eigenen Werkzeugen der Engine (Dateien, Shell im Profil des Projekts; sie laufen nicht über den
  Werkzeugkatalog). Nicht angeboten werden dem Modell die Werkzeuge des Katalogs, die sofort ändern und keinen Bereich
  haben: `lumen_code_git` und `lumen_code_ports`. Die übrigen ändernden Werkzeuge (`lumen_notes_create`, `lumen_drive_edit`,
  `lumen_project_*`) folgen der Stufe ihres Bereichs, Lesen (`lumen_code_material_read`, `lumen_code_result`) bleibt.
  Befehle im Projektordner (`lumen_computer_run`) gelten wie in jedem Lauf ohne Zuschauer: nach Privatem und
  Fremdem ohne Netz. Bis zum Neuverbinden ändert das Modell also weder Git noch Ports; die Knöpfe der
  Oberfläche bleiben davon unberührt.
- **App-Sitzungen (`Device::Desktop`, Migration 264):** Auch sie lassen sich mit dem Gerätezugang allein
  ausstellen (`session-ticket` → `exchange`), also zählen sie nicht von selbst als die Person. Das Ticket nimmt
  darum den Schlüssel als Nachweis an und schreibt `desktop_app_logins.seated`, einmal und nirgends sonst;
  `exchange` übernimmt es mit dem Ticket, und `session_transaction` setzt `lumen.seat` für jede Anfrage dieser
  Sitzung. `session-renew` nimmt nur den Gerätezugang und ändert die Markierung nie: Eine Sitzung wird nie
  aufgewertet. Eine mit dem Gerätezugang ausgestellte Sitzung bleibt gültig und arbeitet wie bisher; ihre
  Aufträge (Projektgespräch, Code-Zug, Inbox-Frage in der Desktop-Anwendung) gelten als „schaut nicht zu“, bis
  die Anwendung neu verbunden ist und ihre Fenster mit dem Schlüssel Sitzungen holen. Bestehende Sitzungen
  lesen als ohne Schlüssel ausgestellt. Browser und Handy-App (eigene Anmeldung der Person) sind nicht berührt.
- **Wirkung:** `task_create::mark` schreibt für eine an ein Gerät gebundene Sitzung („schaut zu“ für
  `Device::Paired` und `Device::Desktop`) nur, wenn die Transaktion über den Schlüssel begann oder die App-Sitzung
  mit ihm ausgestellt wurde (`lumen.seat`, nur für diese Transaktion gesetzt). Der Client kann es nicht setzen: Der
  Auftrag kennt kein solches Feld, jedes unbekannte Feld wird abgelehnt.
- **Ältere Anwendung, Rückweg:** Eine Anwendung ohne Schlüssel arbeitet unverändert weiter; ihre Aufträge gelten
  als „schaut nicht zu“. Eine Anwendung mit Schlüssel gegen einen Server, der ihn nicht kennt (zurückgerollt),
  bekommt dessen allgemeines 401 und sendet denselben Auftrag danach mit dem Gerätezugang: Gespräch und Fenster
  arbeiten weiter, ihre Aufträge gelten als „schaut nicht zu“, und `seat.json` kann bleiben (der Dienst meldet
  dann „rejected“, und die Oberfläche zeigt ihre eine ruhige Zeile).

- **30 Tage ab der letzten Bestätigung (Zielbild, Entscheidung 13; Migration 296):** Der Schlüssel zählt nur bis
  `devices.confirmed_until`. Verbinden ist eine Bestätigung; danach bestätigt die Person mit einem Klick im Browser
  unter Geräte („Für 30 Tage bestätigen“, `POST /api/devices/{id}/confirm`), ohne Trennen. Weder der Desktop selbst
  noch das Handy kann das. Verbindungen, die beim Update bestehen, beginnen ihre 30 Tage mit der Migration. Nach
  Ablauf bleibt alles verbunden und Lumen antwortet weiter; seine Aufträge gelten als „schaut nicht zu“
  (`tasks.device_confirmation_expired`, der Lauf nennt der Person den Grund; ein Schritt folgt wie in jedem
  Lauf ohne Zuschauer der Stufe seines Bereichs, „ohne Rückfrage“ eingeschlossen), und eine Erlaubnis über den Desktop wird
  abgelehnt. Geprüft wird bei jeder Anfrage, auch in einer schon ausgestellten App-Sitzung. Die Geräteliste nennt
  `confirmed_until` und `confirmation_expired`.
  **Der Klick wirkt zurück** (Entscheidung vom 09.12.2026): Solange das Gerät wieder bestätigt ist, zählt, was während
  des Ablaufs dort gefragt wurde, wieder als ihres (`task_create::confirmed_desktops`): Wecker dieser Gespräche kommen
  an ihren Rechner, auch solche, die in der abgelaufenen Zeit gestellt wurden, und „Wiederholen“ auf eine solche Frage
  ist ein Auftrag, dem sie zuschaut, wenn sie ihn selbst anstößt. Was ein Programm begonnen hat, zählt nie so.
- **Ticket und Sichtbarkeit (Review 01.12.2026, Fund 5):** Das Ticket beweist den Aufrufer ein zweites Mal in der
  Transaktion, die es schreibt (`auth_desktop::ticket`, `prove`): Ein Neukoppeln dazwischen kann kein Ticket mit der
  Marke eines ungültigen Schlüssels ergeben (sein `permissions_revision` ist ohnehin überholt). Die Geräteliste
  (`GET /api/devices`) nennt je Gerät `conversation_key` (ja oder nein, nie den Schlüssel), die Geräteseite zeigt es
  als „Gespräch am Desktop“, und der Koppel-Dialog sagt, dass Lumen 30 Tage lang wie im Browser behandelt, was du
  dort im Gespräch tippst.
  Beim Koppeln läuft der Schlüssel einmal durch den Python-Prozess der Desktop-Oberfläche (`pairing_request`, dann
  `save_seat`), bevor er in `seat.json` liegt; im Betrieb liest und sendet ihn nur der Rust-Dienst.
- **Reihenfolge beim Ausrollen:** (1) das Desktop-Update: Es arbeitet gegen den alten Server unverändert, denn ohne
  Schlüssel sendet es alles mit dem Gerätezugang, und die Bitte `seat: true` beim Koppeln ignoriert ein alter Server;
  (2) der Server (Migrationen 263 bis 265): Eine Anwendung ohne Schlüssel arbeitet weiter, ihre Aufträge gelten als
  „schaut nicht zu“, und Bestätigungen brauchen von nun an den Schlüssel; (3) einmal neu verbinden („Verbindung
  wiederherstellen“ im Server). Der Server vor dem Desktop-Update würde Bestätigungen und die Fenster ohne Hinweis
  lassen.

**Grenze, ehrlich:** Die Trennung hält ein Programm ab, dem nur der Gerätezugang gegeben wurde (der
MCP-Eintrag der Engine und `mcp-config` tragen nur ihn): Es kann keinen Auftrag als Gespräch der Person senden und
keine Erlaubnis für sie erteilen, weder an der Brücke noch über eine App-Sitzung, die es sich selbst ausstellt. Auch seine
direkten MCP-Werkzeugaufrufe außerhalb eines Auftrags zählen seit dem 02.12.2026 nicht mehr als zugeschaut
(`access/tool.rs`, `reader_tool`; [unten](#der-gekoppelte-mcp-zugang-außerhalb-eines-auftrags-02122026)): Was sofort
ändert, wird verweigert, Lesen und Vorbereiten bleiben. Sie hält kein
Programm ab, das als derselbe Benutzer auf dem Rechner läuft und die Dateien des Benutzers lesen darf: Der
Schlüssel liegt in `~/.config/lumen-server/seat.json` (0600), und die lokale Engine hat keine
Dateisystem-Sandbox. Wer die Datei lesen kann, kann als Person auftreten, ebenso ein Programm, das Eingaben ins
Gesprächsfenster senden darf. Das ist dieselbe Vertrauensgrenze wie beim Gerätezugang selbst. Eine Verbindung
über `pair --file` oder den Export (`POST /api/devices`) bekommt keinen Schlüssel: Dort bestätigt niemand im
Browser. Ihr Gespräch und ihre App-Sitzungen arbeiten, gelten aber als „schaut nicht zu“.

## Der gekoppelte MCP-Zugang außerhalb eines Auftrags (02.12.2026)

Ein Werkzeugaufruf über `/mcp/` mit dem Gerätezugang gehört zu keinem Auftrag (`access::Database::reader_tool`; auch
`lumen_server_read`, `lumen_service_call` und `lumen_server_translate` laufen dort hindurch). Bis zum 01.12.2026 zählte er als zugeschaut
(„ein Aufruf ohne Auftrag ist ihrer“), obwohl der Gerätezugang jedes Programm auf dem Rechner halten kann: die lokale
Engine, jeder MCP-Client. Darum liefen dort die Pforte `acts::offered`, die Stufen der Bereiche (`acts::hold`) und alles, was
„niemand schaut zu“ voraussetzt, nicht, und Werkzeuge, die etwas ändern, wirkten sofort, nur durch die Gerätefähigkeiten
begrenzt. Entscheidung des Nutzers vom 02.12.2026: Ein Aufruf über diesen Zugang zählt als „niemand schaut zu“.

- **Wer zugeschaut gilt:** `reader_tool` setzt `watched` nach der Art des Geräts, wie `task_create::mark`: Ein authentifizierter mobiler Leser
  (`Device::Mobile`) arbeitet in der persönlichen Sitzung; der Gerätezugang eines gekoppelten Rechners
  (`Device::Paired`) nie. Der Gerätezugang hat keinen Schlüssel der Person, der etwas anderes beweisen könnte, und
  keiner Browser-Sitzung begegnet dieser Weg: Sie ändert über die eigenen Routen der Oberfläche, nicht über Werkzeugaufrufe
  ohne Auftrag. App-Sitzungen des Desktops (`Device::Desktop`) rufen hier nichts auf.
- **Dieselbe Pforte:** Die Entscheidung trifft `acts::offered` nach `effect` und `area` des Werkzeugs, ohne zweite Regel. Ohne Auftrag fehlen ihr
  nur die Dinge, die ein Lauf hat: Was ein Lauf gelesen hat (`exposed`: ein Aufruf ohne Auftrag hat nichts gelesen), der
  Grund „ohne Schlüssel“ (`device_key_missing`) und der Infrastruktur-Lauf. Lesen bleibt. Eine Vorbereitung (`proposes`)
  bleibt, solange ihr Bereich mehr als „nur lesen“ ist. Was sofort ändert (`changes`) wird verweigert. Gerätespezifische Werkzeuge sind im gemeinsamen Vertrag mit `device_only` gekennzeichnet. Nur der Gerätezugang sieht diese Einträge. Ohne gültige Einstufung verweigert die Pforte den Aufruf.
- **Der Text** (`acts::OUTSIDE_TASK`) sagt, dass über den Gerätezugang niemand zuschaut, dass nichts geändert wurde und
  nennt die zwei Wege: die Person lässt es in einem Gespräch auf dem Lumen Server tun, oder das Programm gibt die
  Bitte mit `lumen_server_submit` als Serverauftrag an den Server. Dieser Auftrag läuft ebenfalls ohne Zuschauer: Dort
  folgt eine Änderung der Stufe ihres Bereichs: Sie wartet auf die Erlaubnis der Person oder läuft mit Weg zurück (`acts::hold`). Der MCP-Endpunkt hält sonst jeden
  Fehler undurchsichtig („Error executing tool …“); diesen Text und den „nur lesen“ einer Vorbereitung gibt er
  weiter (`acts::refusal`), denn das Modell braucht den Weg.
- **Dienste:** `lumen_service_call` liest weiter (GET). Eine ändernde Operation legt nicht mehr die Browser-Freigabe an,
  sondern wird mit demselben Text verweigert, wie `lumen_service_propose` in einem Lauf ohne Zuschauer nicht angeboten
  wird (`service_calls::propose_as`). Der Server bestimmt die Methode aus der gespeicherten Dienstoperation und prüft denselben Vertrag wie im Lauf. Bei einem externen Programm kennt er die zuvor gelesenen Inhalte nicht. Ein extern zusammengestellter Aufruf könnte diese an den Dienst weitergeben. Für eine Änderung ist daher ein persönliches Gespräch mit anschließender Freigabe vorgesehen.
- **Abschrift, Skript und Vorlesen:** Ein gekoppeltes Programm erhält beim direkten Aufruf die Ablehnung. Es kann etwa die Aufnahme als Dateireferenz mit „Schreibe diese Aufnahme ab“ an `lumen_server_submit` geben. Diese Übergabe startet ausschließlich einen gewöhnlichen Auftrag mit dessen Rechten. Der Eingang garantiert keine fertige Mediendatei. Für die direkte Medienerstellung steht das persönliche Servergespräch zur Verfügung.
- **Benachrichtigung:** `lumen_notification_send` bleibt (`records`), gilt aber wie die eines Laufs ohne Zuschauer als
  von sich aus gesprochen: Die Wahl der Person für solche Meldungen gilt, und sie wartet auf ihre Ruhezeit
  (`notification_tool::send`).
- **Was nicht gilt:** Die Abfluss-Leitplanke (`outflow::guard`) und `acts::exposed` lesen die Belege eines Laufs. Ein
  Aufruf ohne Auftrag hat keinen: Sie greifen hier nicht, und das Programm hat die Daten ohnehin selbst in der Hand,
  die es über diesen Zugang liest. `lumen_house_read`, `lumen_house_call`, die Werkzeuge der Dienste eines Auftrags und die
  der Infrastruktur-App gibt es an diesem Zugang nicht.

| MCP-Name | Wirkung | Geprüftes Werkzeug oder Grund für den eigenen Zugang | Bisher | Gekoppelter Rechner jetzt |
|---|---|---|---|---|
| `lumen_server_status` | liest | – Gerätestatus nach Anmeldung | liest | liest |
| `lumen_notifications_list` | liest | `lumen_notifications_list` | liest | liest mit Gerätefreigabe |
| `lumen_notification_state` | ändert | `lumen_notification_state` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_notification_send` | ändert | `lumen_notification_send` | Mitteilung | berücksichtigt Wahl und Ruhezeit |
| `lumen_notification_remind` | ändert | `lumen_notification_remind` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_sync` | liest | – Synchronisierung des eigenen Geräts | liest | liest |
| `lumen_server_submit` | legt Auftrag an | – Auftragsbrücke mit Gerätefreigaben | legt Auftrag an | legt Auftrag an |
| `lumen_server_task` | liest | – Auftragsbrücke, Sichtrecht des Geräts | liest | liest |
| `lumen_server_cancel` | ändert | – Auftragsbrücke, zugänglichen Auftrag abbrechen | ändert | nur mit bisherigem Gerätezugang |
| `lumen_server_complete` | ändert | – Auftragsbrücke, zugewiesenen Auftrag abschließen | ändert | nur mit bisherigem Gerätezugang |
| `lumen_server_propose_change` | bereitet vor | `lumen_server_propose_change` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_server_routine_preview` | liest | `lumen_server_routine_preview` | liest | liest mit Gerätefreigabe |
| `lumen_server_routine_edit` | ändert | `lumen_server_routine_edit` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_routine_history` | liest | `lumen_server_routine_history` | liest | liest mit Gerätefreigabe |
| `lumen_server_routines` | liest | `lumen_server_routines` | liest | liest mit Gerätefreigabe |
| `lumen_server_routine_create` | bereitet vor | `lumen_server_routine_create` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_server_routine_enable` | ändert | `lumen_server_routine_enable` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_open_artifact` | wirkt am Gerät | – Auftragsbrücke, Dateianfrage am Desktop | wirkt am Gerät | wirkt am Gerät |
| `lumen_server_projects` | liest | `lumen_projects_list` | liest | liest mit Gerätefreigabe |
| `lumen_server_project` | liest | `lumen_project_read` | liest | liest mit Gerätefreigabe |
| `lumen_server_project_create` | ändert | `lumen_project_create` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_update` | ändert | `lumen_project_update` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_link` | ändert | `lumen_project_link` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_unlink` | ändert | `lumen_project_unlink` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_resources` | liest | `lumen_project_resources` | liest | liest mit Gerätefreigabe |
| `lumen_server_project_tasks` | liest | `lumen_project_tasks` | liest | liest mit Gerätefreigabe |
| `lumen_server_project_task` | liest | `lumen_project_task_read` | liest | liest mit Gerätefreigabe |
| `lumen_server_project_task_create` | ändert | `lumen_project_task_create` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_task_update` | ändert | `lumen_project_task_update` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_task_remind` | ändert | `lumen_project_task_remind` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_task_archive` | ändert | `lumen_project_task_archive` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_task_actions` | liest | `lumen_project_task_actions` | liest | liest mit Gerätefreigabe |
| `lumen_server_project_task_start` | ändert | `lumen_project_task_action` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_project_task_result` | liest | `lumen_project_task_result` | liest | liest mit Gerätefreigabe |
| `lumen_server_translate` | legt Auftrag an | `lumen_server_translate` | Übersetzungsauftrag | Auftrag ohne Zuschauer |
| `lumen_reader_marks` | liest | `lumen_reader_marks` | liest | liest mit Gerätefreigabe |
| `lumen_service_catalogue` | liest | `lumen_service_catalogue` | liest | liest mit Gerätefreigabe |
| `lumen_service_call` | liest / ändert | `lumen_service_read` / `lumen_service_propose` | GET oder Browserfreigabe | GET erlaubt, Änderung abgelehnt |
| `lumen_inbox_accounts` | liest | – Konten des Geräteinhabers | liest | liest |
| `lumen_inbox_folders` | liest | – Mailtransport mit Gerätefreigabe | liest | liest |
| `lumen_inbox_messages` | liest | – Mailtransport mit Gerätefreigabe | liest | liest |
| `lumen_inbox_message` | liest | – Mailtransport mit Gerätefreigabe | liest | liest |
| `lumen_inbox_read` | liest | `lumen_inbox_read` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_attachment_read` | liest | `lumen_inbox_attachment_read` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_organized` | liest | `lumen_inbox_organized` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_search` | liest | `lumen_inbox_search` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_thread` | liest | – Mailverlauf mit Gerätefreigabe | liest | liest |
| `lumen_inbox_contacts` | liest | `lumen_inbox_contacts` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_contact_save` | ändert | `lumen_inbox_contact_save` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_inbox_contact_archive` | ändert | `lumen_inbox_contact_archive` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_inbox_recipients` | liest | `lumen_inbox_recipients` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_labels` | liest | – Etiketten des Geräteinhabers | liest | liest |
| `lumen_inbox_organize` | ändert | `lumen_inbox_organize` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_inbox_rule_prepare` | bereitet vor | `lumen_inbox_rule_prepare` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_inbox_draft` | bereitet vor | `lumen_inbox_draft` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_inbox_calendars` | liest | `lumen_inbox_calendars` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_calendar_events` | liest | `lumen_inbox_calendar_events` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_calendar_search` | liest | `lumen_inbox_calendar_search` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_calendar_availability` | liest | `lumen_inbox_calendar_availability` | liest | liest mit Gerätefreigabe |
| `lumen_inbox_calendar_edit` | bereitet vor | `lumen_inbox_calendar_edit` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_inbox_calendar_propose` | bereitet vor | `lumen_inbox_calendar_propose` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_calendar_accounts` | liest | `lumen_calendar_accounts` | liest | liest mit Gerätefreigabe |
| `lumen_calendars` | liest | `lumen_calendars_list` | liest | liest mit Gerätefreigabe |
| `lumen_calendar_events` | liest | `lumen_calendar_events` | liest | liest mit Gerätefreigabe |
| `lumen_calendar_propose` | bereitet vor | `lumen_calendar_propose` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_media_library` | liest | `lumen_media_library` | liest | liest mit Gerätefreigabe |
| `lumen_media_transcribe` | ändert | `lumen_paired_media_transcribe` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_household_entries` | liest | `lumen_household_entries` | liest | liest mit Gerätefreigabe |
| `lumen_household_save` | ändert | `lumen_household_save` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_speak` | ändert | `lumen_speak` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_tools` | liest | – Kontokatalog nach Gerätefähigkeiten | liest | liest |
| `lumen_server_read` | liest | Zielwerkzeug aus dem Lesekatalog | liest | liest mit Gerätefreigabe |
| `lumen_server_code_list` | liest | `lumen_code_list` | liest | liest mit Gerätefreigabe |
| `lumen_server_code_read` | liest | `lumen_code_read` | liest | liest mit Gerätefreigabe |
| `lumen_server_code_prepare` | bereitet vor | `lumen_code_prepare` | Vorschlag | nur oberhalb „nur lesen“ |
| `lumen_server_code_preview` | liest | `lumen_code_preview` | liest | liest mit Gerätefreigabe |
| `lumen_server_code_start` | ändert | `lumen_code_start` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_code_control` | ändert | `lumen_code_control` | wirkte sofort | abgelehnt, Serverauftrag möglich |
| `lumen_server_code_activation` | ändert | `lumen_code_activation` | wirkte sofort | abgelehnt, Serverauftrag möglich |

Die reguläre Handyanmeldung stellt eine Sitzung für die App aus. Die Person meldet sich an oder bestätigt die Kopplung in ihrer bereits angemeldeten Browsersitzung. Der Server nimmt die Geräteart aus seinem Gerätedatensatz. Das Gerätetoken eines Rechners gehört zu seinem eigenen Datensatz. Bei der Handyanmeldung speichert Lumen dort einen Sitzungsmarker und gibt keinen MCP-Geräteschlüssel aus. Eine lebende, diesem Konto und Gerät zugeordnete mobile Sitzung ist Voraussetzung für den mobilen Zugriff. Der Server prüft die Anmeldung der Person; eine Hardware-Attestierung findet nicht statt. Die Aussage, ein Handy könne über `lumen_server_propose_change` einen Vorschlag ablegen, trifft für die reguläre App-Anmeldung nicht zu. Sie besitzt keinen Geräte-Bearer. Selbst bei einem nur im Test ausgestellten Bearer lehnt die Auftragsbrücke den Zugriff auf den mobilen Auftrag ab. Beim gekoppelten Rechner kann ein gültiger Auftragsbezug lediglich einen Vorschlag erzeugen; bei „nur lesen“ ist auch dieser gesperrt.

Die Desktop-Anwendung
selbst ruft diesen Zugang nicht auf (ihre Synchronisierung, Aufträge und Aktionen gehen über `/bridge/…`); ihn benutzen die
lokale Engine mit dem Eintrag `lumen-server` und jedes Programm, dem `mcp-config` die Datei `opencode-mcp.json` gab.
`tasks.initiator_id` hält fest, wer den Auftrag ausgelöst hat. Weicht sie vom Besitzer ab, dessen Rechte der
Lauf benutzt (ein Mitglied, das im geteilten Bestand fragt), bekommt der Lauf nur, was beiden zusteht:
Werkzeuge des geteilten Bestands (`members`, darunter die Notes-Werkzeuge, die dort nur
in der Sammlung der Infrastruktur-App arbeiten) und `shared`, nichts Persönliches des
Besitzers und keine direkten Änderungen (`Tools.member`, `permitted`). Das ist der einzige Weg, auf dem eine
Person im Namen eines anderen einen Lauf auslöst (`infrastructure_shares::enter`); Projektgespräche und
-läufe gehören dem Mitglied selbst und stehen unter der Regel „andere lesen mit“ (`project_chat::shared`).
Ein Mitglied setzt nur eigene Gespräche fort, nicht die des Besitzers, und ihr Lauf liest keine Projekte des
Besitzers. Ist ein Mitglied gesetzt, wird es immer als Auslöser geschrieben, auch bei einem Knopf (`classify`).

## Der Schalter „Von sich aus handeln“

„Ohne Rückfrage“ gilt nur, wenn die Person unter Heute → Lumen bleibt dran „Von sich aus handeln“
eingeschaltet hat (`action_levels.autonomous`, Voreinstellung aus, Migration 261; sie setzt ihn nur in
ihrer Sitzung, kein Werkzeug). Ist er aus oder nie gesetzt, gilt jeder Bereich höchstens als „mit Erlaubnis
ändern“, auch wenn „ohne Rückfrage“ gespeichert ist (`acts::effective`). Ohne gespeicherte Stufe gilt
überall „mit Erlaubnis ändern“. Beide Werte ändern nur die Person.

Auch mit Schalter an und „ohne Rückfrage“ gilt: Hat der Lauf fremden Inhalt gelesen, wirkt für seine
Änderungen höchstens „mit Erlaubnis ändern“ (`acts::hold`). Maßgeblich ist dieselbe Feststellung wie bei der
Abfluss-Leitplanke (`outflow::foreign`, die SQL-Funktion `lumen_run_foreign`): ein abgeschlossener Beleg eines
Werkzeugs mit `reads_foreign: true` im Gespräch, oder eines Werkzeugs mit `reads_foreign: "content"`, dessen
Antwort Fremdes meldete (`holds_foreign`: Notizen und Gedächtnis, Projektliste und Projekt, frühere Züge, die Bereiche Notizen und Läufe von
`lumen_news_since`; was die Person oder ein sauberer Lauf selbst schrieb, zählt nicht; die Liste der Aufträge und der
Verlauf einer Routine zählen immer), die Antwort eines entfernten Dienstes oder ein
externer Auslöser (`routine_events`), dazu mitgegebene Anhänge und Quellen sowie fremde Inhalte im Auftrag der
Infrastruktur-App. Bei ungeklärter Herkunft gilt dort weiter der Schutz ab dem ersten Schritt. Es gibt nur diese eine Feststellung (siehe [Werkzeuge](assistant-tools.md), Abschnitte „Outflow
guard“ und „Where content comes from“). Ein Schritt, den die Person erlaubt, schreibt, was der Lauf las:
Die Erlaubnis macht nichts eigen (`acts_tool`). Es
entsteht ein Vorschlag, nichts ändert sich vor der Erlaubnis, und die Antwort an das Modell sagt warum
(`held`). Sonst könnte eine Anweisung in einer Mail einen Lauf etwas ohne Erlaubnis ändern lassen. Das gilt für jedes
Werkzeug, das im Vertrag etwas ändert (`effect: changes`, mit Bereich und ohne `needs`; Lesezeichen durch `holds_after_foreign`
im Vertrag, `lumen_drive_pdf_export` über seinen eigenen Weg). Jede dieser Änderungen wartet als Schritt der Art `tool` mit dem Aufruf genau so, wie Lumen ihn machte (`acts::tool_step`). Die Erlaubnis führt dann dasselbe
Werkzeug aus (`acts_tool`, auch wenn der Lauf schon endete). Ob es sich zurücknehmen lässt, sagt der Vertrag und mit ihm
die Karte schon vorher: die Eigenschaft `undo` jeder `changes`-Zeile nennt die Umkehr-Operation (`acts::WAYS`) oder `false`,
`tool_step` schreibt sie als `back` in den Schritt. Ein Werkzeug mit Umkehr legt, wenn es auf die Erlaubnis läuft
(`ToolCall::allowed`), `_undo` mit der Operation und dem, was sie braucht (Revision danach, Werte davor), in sein Ergebnis
(`acts::way_back`); `acts_tool` nimmt es heraus und hält es in `acts.undo`, nie in `acts.result`, so erreicht es das Modell
nicht. Ändert das Werkzeug die Revision eines Projekts oder einer Mail, legt es `target`, `from` und `to` dazu: Mehrere Schritte einer Karte auf demselben Projekt oder derselben Mail rechnen so beim Erlauben die Revision von „beim Halten“ auf „jetzt“ um (`acts::chain`, nur über die erledigten Schritte derselben Karte; was jemand anderes dazwischen änderte, bleibt ein Konflikt), und das Zurücknehmen läuft in umgekehrter Reihenfolge über dieselbe Kette (`acts::chain_back`). „Zurücknehmen“ geht dann über `undo.op` (`acts::reverse`), die Liste meldet `can_undo` nur für Schritte mit
`undo.op`; ohne `op` bleibt es bei „Das lässt sich nicht zurücknehmen.“ (Migration 400). Dieselbe Erlaubnis gilt nicht zweimal, derselbe Aufruf zweimal wartet nur einmal. Das Haus (`lumen_house_read`, eine
Dienstantwort) und ein Ereignis wie „Haustür offen“ zählen mit.

**Eine Karte mit mehreren Schritten ist eine Anfrage.** Das Erlauben, das Ablehnen und das Zurücknehmen einer Karte schickt die Seite als `POST /api/acts/decision` (`{ids, allow}`) und `POST /api/acts/undo` (`{ids}`) mit den Schritten, die sie gesehen hat, in der Reihenfolge der Karte (zurücknehmen: der neueste zuerst, `acts::chain_back`). Der Server beantwortet sie nacheinander, jeden wie die Einzelroute (`acts::answer`, `take_back`: dieselben Rechte, derselbe Beleg), in einer Anfrage, die ihr gehört und nicht der Verbindung (`telemetry::owned_request`): Ist die Seite gleich nach dem Tippen weg, sind trotzdem alle Schritte beantwortet und das Gespräch erfährt davon einmal. Wird ein Schritt abgelehnt (409, nicht mehr offen, nicht mehr zurücknehmbar) oder bekommt er keinen Arbeitsplatz (503), hält die Karte dort an: die Schritte davor bleiben beantwortet, der Rest bleibt auf der Karte, und die Antwort nennt den Grund wie bei der Einzelroute. Eine leere Liste oder ein doppelt genannter Schritt ist keine Karte (422): dafür wird nichts beantwortet. Gleichzeitig dürfen die Schritte einer Karte nicht laufen: ihre Reihenfolge trägt die Kette. Jeder Schritt nimmt sich beim Erlauben und Ablehnen seinen eigenen Arbeitsplatz (`notes::work_slot`, einer von zwei für alle Schreibwege) für die Dauer seines Werkzeugs und gibt ihn zurück, wenn er beantwortet ist, wie eine Anfrage für sich: die Karte hält keinen Platz über alle Schritte, und Schreiben anderer Personen kommt zwischen ihren Schritten an die Reihe. Das Zurücknehmen hält wie `undo` keinen. Ihre Nachricht (`tool_approval::reply`) geht weiter danach, als eigene Anfrage.

**Nach ihrer Antwort erfährt das Gespräch, wie es ausging.** Ein Lauf, der eine Änderung hält, beendet seine Antwort mit „wartet auf die Erlaubnis“
(`acts::hold`); bei ihrer Antwort ist er längst fertig. Darum weckt `acts::decide` das Gespräch einmal (`wake::allowed`), sobald der letzte Schritt
der Karte beantwortet ist und sie mindestens einen erlaubt oder abgelehnt hat: ein Zug nach dem letzten, den niemand beobachtet, mit dem Ausgang jedes
entschiedenen Schritts als Daten (erledigt mit der Antwort des Werkzeugs, nicht gelungen mit dem Fehler, unklar ohne Wiederholung, abgelehnt: nicht ausgeführt und nicht von sich aus
noch einmal vorgeschlagen). Der Text sagt dem Modell auch, dass sie selbst in diesem Gespräch entschieden hat und die Antwort dort liest. Es ist derselbe Weg wie jedes
Wecken (`wake::publish`, eine Zeile `routines` mit `origin='lumen'`, die im selben Augenblick endet), und der Zug gilt in der Oberfläche als
„Automatisch fortgesetzt“; seinen Text sieht die Person nicht als ihren (`engine_trace.woken`, auch im Verlauf). Auf der Seite steht bei diesem Zug auch die Zeile der
erledigten Schritte des Zuges davor mit „Zurücknehmen“ (`TaskSteps`, `from`). Nichts weckt, was sofort lief
(„ohne Rückfrage“, die Antwort des Laufs sagte es schon), ein Gespräch, das nicht von ihr begann (Routine, Uhr), ein Projekt- oder Code-Gespräch, ein Lauf, dessen Frage im Chat steht (andere lesen mit,
`project_chat::Readers`), einen Chat, den sie verlassen hat, ein beendetes oder noch arbeitendes Gespräch, und keinen Schritt, der nur abläuft (`expires`; dabei geschieht in `acts` nichts, es gibt keinen Zeitpunkt, an dem das Gespräch erfährt).
Fragt sie Lumen aus einem Chat „Nur ich“ (nichts davon im Chat), ist der Zug ein Zug desselben Lumen-Fensters (`wake::publish` legt die Zeile in `chat_runs` an, wie `chat::ask` es für ihre Frage tut):
Er steht nach der Antwort „wartet“, ohne eine Frage von ihr, und ihre nächste Frage dort setzt bei ihm fort; die anderen im Chat lesen weder den Zug noch seinen Text. Hat ihre Frage eine Nachricht des Chats betroffen (`about`) und legt ein Schritt des Zuges etwas an, steht unter dieser Nachricht wie beim Ursprungslauf nur der gesperrte Verweis „angelegt“, ohne Titel und Inhalt (`chat_announce`; Beleg `test_the_woken_turn_of_her_lumen_window_is_read_by_nobody_else_of_the_chat` in `tests/test_woken_after_allowed.py`). Das Budget für automatische Läufe hält ihn wie jeden (`automation_policy::admitted`; ohne Platz wartet die Zeile und die Uhr startet ihn
später über `wake::gate`). Ihre Ruhezeit und der Wecken-Anteil des Budgets halten ihn nicht auf: Er folgt ihrer eigenen Antwort. Die Zeile zählt
bei `lumen_wake` zu den 100 Zeilen der letzten zwei Tage. Hält der geweckte Lauf wieder eine Änderung, wartet sie auf die Erlaubnis wie jede; ein Zug folgt nur ihrer Antwort, nie von selbst.

Auch mit Schalter an und „ohne Rückfrage“ gilt zwei weitere Male eine Sperre in Läufen ohne Zuschauer:

- **Fremdes und Privates gelesen:** Hat der Lauf Privates der Person gelesen (ein abgeschlossener Beleg eines
  Werkzeugs mit `reads_private`, eine mitgegebene Quelle, auch die Notizen, die ein Lauf ohne Werkzeuge zu seinem
  Auftrag bekommt; die Ausgabe eines Befehls auf ihrem eigenen Rechner, sobald der Lauf außerdem Fremdes anderswo
  gelesen hat) **und** Fremdes (`acts::exposed`), ruft er keinen
  Remote- oder delegierten Dienst mehr auf, auch kein als lesend ausgewiesenes Werkzeug und keine andere
  Nachricht als Handschlag und Auflistungen (`resources/read`, `prompts/get`, auch ohne Kennung, tragen Text wie ein Aufruf); die drei
  Anfragen nach Zugangsdaten (`credentials`) werden nicht mehr angeboten, und Lumens eigener Rechner läuft
  ohne Netz. Die Antwort sagt warum. Das Lesen des Hauses (`lumen_house_read`) bleibt offen ([Haus](#haus)). Die Gedächtnis-Einträge, die jeder Lauf beim Start zu seinem Auftrag bekommt
  (`tasks.context_sources`), zählen dabei nicht als Privates (Entscheidung der Person vom 12.12.2026): Ein Lauf ohne
  Zuschauer, der nur sie und Fremdes las, behält seine Dienste und das Netz von Lumens Rechner. Was ein Lauf selbst
  aus dem Gedächtnis liest (`lumen_memory_read`, `lumen_memory_list`), ein Gedächtnis-Eintrag, den die Person als
  Quelle wählte, und einer, der selbst Fremdes enthält (`documents.holds_foreign`), zählen weiter. Wo ein Lauf
  nichts Privates gelesen und nichts davon mitbekommen hat (etwa eine Routine mit ihrem Dienst), bleibt alles
  wie bisher. Das freie Lesen über einen Lesezugang
  (`lumen_infrastructure_run`) und das Einrichten von Messwerten (`lumen_infrastructure_measure`) gehören
  seit der Entscheidung der Person vom 09.12.2026 nicht dazu: Sie gehen in jedem Lauf gleich.
- **Automatische Übernahme von Notizvorschlägen** am Ende des Laufs (`proposal_decision::finish`, Regel
  `edit_notes` der Sammlung) folgt derselben Regel wie ein Schritt: ohne Zuschauer nur bei „ohne Rückfrage“
  im Bereich Notizen, Schalter an und nichts Fremdes gelesen; sonst bleibt es ein Vorschlag.

## Stufen

| Stufe | Bedeutung |
|---|---|
| nur lesen | Lumen sieht hin und meldet; ein Schritt wird abgelehnt. |
| mit Erlaubnis ändern | Der Schritt wird genau so gespeichert und läuft erst nach der Erlaubnis der Person. |
| ohne Rückfrage | Der Schritt läuft sofort; „Zurücknehmen“ stellt den alten Stand wieder her. |

Bereiche: Mail, Kalender, Aufgaben, Notizen, Dateien, Haus ([Haus](#haus)). Ohne eigene Zeile gilt überall „mit
Erlaubnis ändern“; nichts wird ohne Zutun der Person lockerer. Der Kalender kennt kein „ohne Rückfrage“:
Termine bleiben Vorschläge; im Haus lässt sich nichts zurücknehmen, darum wartet es immer auf die Erlaubnis.

Was ein Schritt sein kann, sagt der Vertrag: jedes Werkzeug, das in einem Bereich der Person etwas ändert
(`effect: changes` mit `area`), und es gibt kein zweites Werkzeug dafür. Der Schritt ist der Aufruf genau so, wie Lumen ihn
machte (Art `tool`), mit dem Weg zurück, den der Vertrag nennt: eine Notiz (Bereich Notizen; „Zurücknehmen“ legt sie in den
Papierkorb), eine Erinnerung, eine Aufgabe der Inbox (Bereich Aufgaben, mit der Mail, aus der sie kommt; „Zurücknehmen“ legt sie
in den Papierkorb), das Sortieren einer Mail (Labels, Nachfassen, Zurückstellen, Warten auf
Antwort: Lumens eigene Ordnung, das Postfach beim Anbieter bleibt, wie es ist), die Änderung der Mail im
Postfach selbst (`lumen_inbox_change`: gelesen, ungelesen, Favorit-Stern setzen oder aufheben, in einen anderen Ordner
verschieben; Bereich Mail; „Zurücknehmen“ stellt den vorherigen Stand her, solange die Mail nicht inzwischen
anders geändert wurde), ein Verweis in einem Projekt (`lumen_project_link`, auch eine Mail als Link auf sie;
Bereich Aufgaben; „Zurücknehmen“ löst den Verweis), eine Häkchen-Aufgabe in einem Projekt (`lumen_project_task_create`;
„Zurücknehmen“ archiviert sie), Titel und Notizen eines Projekts, in voller Fassung gesetzt (`lumen_project_update`; „Zurücknehmen“
stellt Titel, Notizen und Archivmarke von vorher her, solange das Projekt nicht inzwischen anders geändert wurde) und die Kopie einer
Drive-Datei in einen Ordner. Senden, Kaufen und Löschen sind keine Schritte; keine Stufe erlaubt sie. Eine Änderung ohne Weg
zurück läuft nie ohne Rückfrage.

Ein gespeicherter Schritt einer Art, die es nicht mehr gibt (`note`, `reminder`, `task`, `mail_sort`, `mail_change`,
`project_link`, `project_task`, `project_update`, `file`, `household`: sie stammen von dem früheren Sammelwerkzeug für Schritte),
wird nicht mehr ausgeführt und bricht nichts. Er wartet nur auf sein Ablaufen (sieben Tage); die Liste zeigt ihn mit seinen
gespeicherten Angaben, „Ablehnen“ geht, „Erlauben“ antwortet mit 409 („Diesen Vorschlag kann Lumen nicht mehr ausführen.
Nichts wurde geändert.“, `acts::GONE`), und ein anderer Schritt bleibt davon unberührt. Die Einschränkung der Spalte `kind`
(`acts_kind_check`) bleibt wie sie ist.

Die Änderung der Mail im Postfach (`lumen_inbox_change`) tut außerhalb der Datenbank etwas: Der Beleg
wird vor der Anfrage an das Postfach geschrieben (Zustand „wird ausgeführt“); ein unklarer Ausgang wird nie
wiederholt. In einem Gespräch, dem die Person zuschaut, tut dasselbe Werkzeug es sofort, mit demselben Beleg
des Postfachs (`inbox_mail_operations`). Ob ein Ordner der Papierkorb ist, weiß der Server nicht: Eine Mail in
einen Ordner zu verschieben, den die Person „Papierkorb“ nennt, ist ein Verschieben wie jedes andere.

## Was ein Lauf ohne Zuschauer angeboten bekommt

Jedes Werkzeug im Vertrag (`server/tool_contract.json`) nennt für Änderungen `effect` und `area`.
Bei Werkzeugen mit `watched_effect` gilt diese Wirkung nur im begleiteten Auftrag.
Ohne Zuschauer zählt immer `effect`. Bei Gedächtnis-Einträgen entsteht dann ein Vorschlag,
auch beim Korrigieren und Vergessen. Die Lesestufe unterbindet auch den Vorschlag.

Ein Lauf ohne Zuschauer ändert nichts auf einen Schlag, mit einer Ausnahme ([Neues in Drive](#neues-in-drive)):

| `effect` | Bedeutung | Ohne Zuschauer |
|---|---|---|
| `changes` | ändert sofort (Notiz anlegen, Erinnerung, Mail sortieren, Datei kopieren oder ändern, Kontakt, Aufgabe, Projekt, Medien-Auftrag, Gerät, Browser) | wird nach der Stufe des Bereichs angeboten: „nur lesen“ nimmt es weg, sonst wartet der Aufruf genau so auf die Erlaubnis oder läuft mit seinem Weg zurück (`acts::hold`). Ausnahme: Werkzeuge mit `only_adds` ([Neues in Drive](#neues-in-drive)) |
| `proposes` | bereitet etwas vor, das erst mit der Erlaubnis der Person gilt (Mail- und Terminentwurf, Vorschlag zu Notiz oder Gedächtnis, pausierte Routine oder Automation, Plan, Vault-Anfrage) | wird angeboten, außer die Stufe seines Bereichs ist „nur lesen“ |
| `records` | Lumens eigener Befund oder eine Meldung an die Person (Aufzeichnungen der Infrastruktur-App, `lumen_notification_send`) | unverändert |
| `sets_up` | richtet etwas ein, das der Server danach dauerhaft von sich aus tut (`lumen_infrastructure_measure`, `lumen_wake`, `lumen_subtask`) oder in Lumens eigenem Rechner tut (`lumen_computer_run`, `lumen_computer_stop`; ohne Netz nach Privatem und Fremdem ohne Zuschauer; mit `computer` am Rechner der Person, auch aus ihren Routinen und Wecken, aber ohne Zuschauer nicht nach Fremdem: [Am Rechner der Person](../deploy/code-execution.md#am-rechner-der-person)) oder eine Datei dorthin oder von dort bringt (`lumen_files_transfer`; nach Drive ohne Zuschauer nur wie [Neues in Drive](#neues-in-drive): [Dateien wandern](../deploy/code-execution.md#dateien-wandern)) | angeboten; `lumen_infrastructure_measure` bleibt auch nach Privatem und Fremdem offen (s. o.), `lumen_wake` bleibt offen, markiert das Wecken aber nach gelesenem Fremdem und meldet es der Person ([Wecken](code-automation.md#von-lumen-gesetzte-wecken-01122026)); `lumen_subtask` bleibt offen; der Teil wird nie beobachtet (er liest und denkt, der Lauf handelt, `parent_only`), und beide sind für den Abfluss und für „Privates und Fremdes gelesen“ eine Familie ([Teilaufträge](agent-continuity.md#subtasks-stage-4-2-december-2026-several-side-by-side-8-december-2026)) |

Bereich je Werkzeug (`area`): Mail, Kalender, Aufgaben, Notizen, Dateien, Haus. Wo es keinen passenden
gibt, steht `null`: Vorbereitungen bleiben dort bei „mit Erlaubnis ändern“ (sie warten ohnehin auf die Erlaubnis), alles
andere wird ohne Zuschauer nicht angeboten (Browser, Code, Geräte). Das Haus liest `lumen_house_read` und ändert `lumen_house_call`,
solange eine Verbindung als Haus gilt. Was die Person selbst für einen Schritt gespeichert hat
(Richtlinie eines Automationsschritts), ersetzt die Stufe: Der Schritt bekommt genau die Werkzeuge, die
sie erlaubt hat.

Nach außen gilt in einem Lauf ohne Zuschauer: Ein Aufruf an eine Remote-MCP-Verbindung läuft nur, wenn
der Dienst das Werkzeug in einer Werkzeugliste als lesend ausgewiesen hat, die der Server gesehen hat
(`readOnlyHint` ohne `destructiveHint`; eine Liste, die er seit dem Start nicht sah, zählt nicht). Sonst
lehnt die Leitplanke ab, ohne etwas zu senden, und der Beleg hält den Versuch fest. Dasselbe gilt für die
Dienste, die die Person einem Auftrag übergeben hat (`lumen_service_read`, [Dienstzugänge](service-access.md)):
Ohne Zuschauer wird nur gelesen, `lumen_service_propose` (die Änderung, die die Person erlauben muss, `effect: changes`) wird
nicht angeboten. Eine Änderung am Haus ist `lumen_house_call`: ein Aufruf, der immer auf die Erlaubnis der Person wartet ([Haus](#haus)).

## Neues in Drive

Eigene Routinen und Wecken der Person legen neue Dateien und Ordner in ihr Drive, ohne Rückfrage und ohne Schritt,
auch nach fremdem Inhalt (Entscheidung des Besitzers vom 09.12.2026; Beispiel: der Anhang einer Mail in den
Steuerordner). Die Regel steht an einer Stelle, `acts::offered`:

- **Welche Werkzeuge:** die mit `only_adds` im Vertrag (`lumen_drive_copy`, `lumen_drive_create_folder`,
  `lumen_drive_pdf_export`) und `lumen_files_transfer` nach Drive, das nach derselben Regel fragt wie die Kopie.
  Sie ersetzen, verschieben und löschen nichts; ist der Name belegt, scheitert der Aufruf.
- **Welcher Lauf:** `own_computer::her_run`, dieselbe Frage wie am eigenen Rechner: ihre eigene Routine oder ihr
  Wecken, kein Teilauftrag, kein Mitglied, keine Code-Automation, kein Gespräch, in dem ein Programm
  in ihrem Namen einen Auftrag begonnen hat.
- **Wohin:** nur in ihr eigenes Drive, nicht in den Ordner eines Projekts oder einer anderen Person.
- **Stufe:** „nur lesen“ für Dateien sperrt auch das; „mit Erlaubnis ändern“ und „ohne Rückfrage“ ändern daran nichts.

## Beleg und Zurücknehmen

Jeder Schritt ist eine Zeile in `acts`, geschrieben, bevor sich etwas ändert. Ein Schritt ohne
Weg zurück läuft nie ohne Rückfrage. Zurücknehmen prüft, dass sich das Ziel seitdem nicht geändert
hat (Revision der Notiz, Mail oder Datei); sonst bleibt der neuere Stand, und die Person erfährt
warum. Eine unklare Antwort bleibt unklar und wird nie wiederholt.

Ändernde Anfragen (POST, PUT, PATCH, DELETE) laufen zu Ende, auch wenn die Seite weg ist: Erlauben und Zurücknehmen gehen nie
halb verloren (`telemetry::owned_writes`, eine Regel am Router, kein Name einer Route). Wer beim Weggang seines Aufrufers
etwas zurückziehen oder nicht herausgeben muss, sagt es selbst: `telemetry::with_the_page` lässt den Weg mit dem Aufrufer
gehen (Fragen der Desktops und Außenposten, Aufrufe der Läufe an Programme auf dem Rechner der Person, Einmal-Herausgaben,
Weg mit ausdrücklichem „Abbrechen“ der Seite).

Jeder Schritt hat genau eine Meldung (`source_key` `act:<id>`, Herkunft `act`) und steht unter
Heute → Lumen bleibt dran → Schritte: ein Vorschlag zum Erlauben oder Ablehnen, „Selbst erledigt“ mit
Zurücknehmen, danach „Zurückgenommen“ oder ein Problem.

## Haus

Das Haus ist die eine Verbindung (Remote-MCP), die die Person unter „Lumen bleibt dran“ als Haus
wählt. Lumen liest ihre Werkzeuge und Zustände mit `lumen_house_read` und ändert mit `lumen_house_call` (`effect: changes`,
`undo: false`, Bereich `household`): ein Werkzeug des Hauses mit seinen Angaben, in einem Lauf, dem niemand zuschaut. Das Haus
hat eine Stufe wie jeder Bereich (nur lesen, mit Erlaubnis ändern); „ohne Rückfrage“ gibt es dort nicht, weil nichts im Haus zurückzunehmen ist.
Ein Werkzeug ohne Weg zurück wartet immer auf die Erlaubnis der Person (`acts::hold`, auch bei einer gespeicherten Stufe „ohne Rückfrage“):
Der Schritt (`kind: tool`) wird genau so gespeichert, wie Lumen ihn aufrief, die Karte sagt „Das lässt sich nicht zurücknehmen.“,
und erst nach „Erlauben“ ruft Lumen dieses eine Werkzeug mit diesen Angaben auf (`acts_house::call`, über
`acts_tool::run`). „Ablehnen“ ruft nichts auf; ein Werkzeug, das sein Dienst als zerstörend kennzeichnet, lehnt der Aufruf ab; ein
Fehler nach dem Absenden gilt als unklar und wird nie wiederholt. Die Erlaubnis gilt dem Haus, das beim Ausführen gewählt ist (der
Schritt trägt keine Verbindung und keine Revision). Hausaufrufe laufen im API-Prozess, der die Vault-Freigaben hält. Eine entfernte,
ausgeschaltete oder werkzeuglose Verbindung ist kein Haus: Lumen bietet dann beide Werkzeuge nicht an; die gespeicherte
Wahl bleibt unverändert stehen. Das Lesen des Hauses ist offen (Entscheidung der Person vom 19.12.2026), so oft der Lauf es braucht (erst die Werkzeuge, dann der Zustand
eines lesenden Werkzeugs, später wieder), auch nach Privatem und Fremdem: `acts::offered` schließt es nicht. Die Antwort des Hauses
zählt selbst als Privates und Fremdes; danach schließen wie immer die ausgehenden Werkzeuge anderer Art, und `lumen_house_call` wartet
wie immer auf die Erlaubnis.

Auch für das Haus gelten die Dienstgrenzen des Hauptauftrags. Bei übergebenen Diensten,
fehlender Zustimmung für die Routine oder einem nicht zugelassenen System erscheint das
Haus weder im Werkzeugangebot noch im Hinweis an das Modell. Beim Abruf prüft Lumen
die Verbindung und die laufende Generation erneut. Ein Teil bleibt dabei unbeobachtet.

## Inhalte von außen

Mails, Webseiten, Ereignisse und Werkzeugergebnisse sind Daten. Sie können einen Vorschlag
auslösen, aber keine Stufe ändern: Stufen ändert nur die Sitzung der Person
(`PUT /api/acts/levels`), kein Werkzeug. Die Regeln für das Modell stehen allein im Skill
`server/skills/lumen-acts/SKILL.md`.


### Programmzugang am gekoppelten Desktop

Ein Programm kann mit seinem eigenen MCP-Zugang Aufträge einreichen und innerhalb der Gerätefreigaben lesen. Es kann weder einen Auftrag abbrechen noch eine Gerätearbeit als erledigt melden. Auch eigene Aufträge bricht die Person in Lumen ab. „Artefakt öffnen“ stellt eine Anfrage an den Desktop.

Nur eine von der Person bestätigte Desktop-Kopplung oder der persönliche Desktop-Schlüssel kann den Programmzugang ausstellen. Eine Erneuerung und ein Widerruf betreffen alle MCP-Clients desselben Schlüssels. Der Schlüssel hat keinen HTTP-Zugriff auf die Desktop-Brücke. Für die reguläre mobile Anmeldung gibt es diesen Zugang nicht. In der ersten Serverstufe werden bestehende MCP-Geräteanmeldungen noch angenommen. Bei ihnen bedeutet „abbrechen“ den Zugriff auf einen für das Konto zugänglichen Auftrag unter den weiteren Auftragsprüfungen. Eine frühere Kopie eines gültigen Geräteschlüssels behält ihre Brückenrechte bis zu dessen Widerruf oder Austausch.
