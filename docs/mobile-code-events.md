# Mobile Code: Ereignisse und geprüfte Ausführung

Additiver Vertrag auf Server `235abcc`. Die vorhandene v3-Engine führt aus;
Mobile speichert und prüft denselben Plan. Keine lokale zweite Ereignisengine.
Dieser Vertrag beschreibt den Kandidaten, nicht eine bereits erfolgte Installation.

## Katalog

`GET /api/code-library/event-catalog` liefert `{version:1,categories:[...]}`.
Jede Kategorie hat `id`, `title`, `trigger_kinds`, `available`, `requires_setup`,
`sources` und `setup` (bestehender App-Bereich). `sources` enthalten nur lesbare
eigene Quellen: `id`, `title`, ggf. `revision`; keine Zugangsdaten. Acht IDs:
`file`, `message`, `calendar`, `project`, `note`, `service`, `clock`, `manual`.
Fehlende Verbindungen werden als Einrichtungsschritt angezeigt; keine erfundene
Quelle und keine Aktivierung einer bloßen Beispielnachricht.
Dienstquellen ergänzen `available`, `requires_setup` und den expliziten
`setup`-APIpfad. Eine vorhandene Dienstverbindung bleibt auswählbar, auch wenn
der authentifizierte Eingang und eine echte Beispielmeldung noch fehlen.
Datei- und Ordnernamen respektieren die aktuelle Drive-/Photos-Gerätefreigabe.

## Gespeicherter Plan

Kompatibilitätsgrenze für ältere Editoren: `PUT /api/code-library/{id}`
akzeptiert optional `event_settings_version:1`. Wenn ein bestehender v3-Start
einen neuen Ereigniskind oder `trigger.event`/`trigger.recursive` enthält, braucht
eine Änderung seines geparsten Startconfig-Objekts diese ausdrückliche
Unterstützung. Ohne sie folgt 409 vor jeder Änderung/Pause. Bloße
JSON-Formatierung und Änderungen an Titel/Aktionen bei unveränderter Quelle
bleiben möglich. Rechte und Entry-CAS werden weiterhin geprüft. Create braucht
den Marker nicht. Der alte Web-Editor erhält dadurch keine neuen Eventregler,
kann erweiterte Einstellungen aber nicht unbemerkt beim Quellenwechsel löschen.

Unverändert `Entry.kind="automation"`, `Entry.definition.flow` als JSON-String:
`{version:3,nodes:[{id:"32 lowercase hex",kind:"manual",title:"Wenn",config:"JSON"},...]}`.
`manual` ist die bestehende technische Startbausteinart für alle Auslöser.

| Kategorie | Startconfig (`manual.config`, als JSON-String speichern) |
| --- | --- |
| Manuell | `{kind:"text",text:"gewählte Eingabe"}`; bestehende Inhaltsbausteine `blocks` bleiben nutzbar |
| Zeitplan | bestehende Quelle plus `trigger:{kind:"clock",clock:{kind:"daily",time:"09:00",date:"2026-10-24",days:[0],month_day:1,minutes:60},timezone:"Europe/Zurich"}`; once/daily/weekly/monthly/interval |
| Datei | `{kind:"file",ref:{kind:"file",id:UUID,revision:1,mode:"reference"},trigger:{kind:"file"}}` oder `trigger:{kind:"folder",folder_id:UUID,revision:1}` mit expliziter Testdatei; nur beim Ordner optional `event:"any"|"created"|"changed"` und `recursive:true|false` (Standard false). Unterordner behalten ihre eigenen Rechte. Neue Dateifamilien verwenden bei schnellen Ersetzungen den neuesten Inhalt, gelten aber weiterhin als hinzugefügt |
| Projekt | `{kind:"project",project_id:UUID,revision:1,trigger:{kind:"project",event:"any"}}`; event `any`, `task_status`, `task_created`, `material` |
| Notes | `{kind:"file",ref:{kind:"note",id:UUID,revision:1,mode:"reference"},trigger:{kind:"note",event:"changed"}}`; event `changed` oder `created`; für `created` ist `trigger.project_id` Pflicht. Die gewählte Notiz dient nur als Testbeispiel, neue lesbare Projekt-Notizen ersetzen sie. Auch nachträgliches Projektverknüpfen wird erkannt; Projektmitgliedschaft allein erteilt keine Notizrechte |
| Nachricht | `{kind:"message",text:"",trigger:{kind:"message",account_id:UUID,mailbox:"INBOX",sender:"",sample:{uid:123,validity:"456"}}}`; tatsächlicher IMAP-Zugang; sample aus ausgewähltem Postfach |
| Termin | `{kind:"calendar",text:"",trigger:{kind:"calendar",account_id:UUID,calendar:"/ausgewählter/kalender/",event:"upcoming",minutes:30,sample:{uid:"event UID",start:"ISO8601"}}}`; event `created`, `changed`, `upcoming` |
| Dienst | `{kind:"text",text:"",trigger:{kind:"service",service_id:UUID,revision:1,event:"",sample_id:UUID}}`; nur echte authentifiziert angenommene Meldungen dieser eingerichteten Verbindung |

Strukturprüfung erlaubt ungebundene Entwürfe. Test/Aktivierung verlangen eine
konkrete verfügbare Quelle. Nachricht/Kalender nutzen bestehende Connectoren mit
deren Rechte-/Widerrufsprüfung; Inhalt wird nicht aus freiem Clienttext erfunden.

`condition.config` bleibt JSON-String, z.B.
`{all:[{field:"extension",op:"equals",value:"pdf"},{any:[{field:"filename",op:"contains",value:"Rechnung"},{field:"filename",op:"contains",value:"Invoice"}]}]}`.
`all`, `any`, `not` bleiben rekursiv, typisiert und an verfügbare Felder gebunden.

## Ereignis prüfen

`POST /api/code-library/{id}/event-test`:

* `{revision:N,mode:"explain",event?:{duplicate:false,own_change:false,...}}`
  prüft Quelle/Auslöserfilter/Bedingungen und erklärt Nichttreffer, Duplikate und
  eigene Änderungen. Antwort `{mode:"explain",qualified:false,writes:false,
  matched:Bool,trace:[{stage,title,matched,reason}],entry_revision:N}`.
  Eigene Beispiele sind ausschließlich Erklärung und qualifizieren nie.
* `{revision:N,mode:"run",idempotency_key:UUID}` startet den vorhandenen echten
  `testing:true`-Lauf mit real ausgewählter Quelle. Antwort
  `{mode:"run",qualified:false,writes:false,entry_revision:N,run:MobileCodeRun}`.
  Danach `GET /api/code-library/{id}/block-runs?selected=RUN`. Erst ein tatsächlich
  erfolgreich abgeschlossener Test des vollständigen gespeicherten Plans erlaubt
  Aktivierung. Lesen/KI real, Ergebnisaktionen unterdrückt. Test verbraucht keine
  Ereignisse/Änderungsstände und aktiviert nichts.

Bestehende Pfade bleiben: `block-preview`, `block-runs`, `block-trigger`.
Aktivierung `PATCH .../block-trigger` mit
`{revision:entryRevision,trigger_revision:statusRevision,enabled:true}`; kein
simulierter Testtoken und kein Bypass. Änderungen entziehen die alte Freigabe.

## Spätere Bestätigung

Ein echter Lauf hält am `approval`-Baustein haltbar an und erzeugt eine
deduplizierte Entscheidungskarte `origin:{kind:"code_run",id:runID}`. Öffnen führt
zum selben Lauf. `POST .../block-runs/{runID}` mit
`{revision:runRevision,action:"approve"}` bestätigt genau diesen aktuellen Lauf;
`cancel` lehnt ab. Erneute Rechte-/Versionsprüfung vor weiteren Aktionen.
Die vorhandene Worker-Ausführung setzt danach fort, auch bei geschlossener App.
Testläufe erzeugen keine Entscheidungskarte/Zustellung.

Erläutern liest die gewählte Quelle tatsächlich, verwendet aber keine KI und führt keine Ergebnisaktion aus. Bedingungen nach KI/anderen datenverändernden Schritten bleiben `pending`, `matched:null`, `requires_full_test:true`. Dasselbe gilt für einen ereignisspezifischen Filter, wenn das Beispiel kein `event`-Metadatum enthält. Sie werden nicht als sicherer Nichttreffer ausgegeben. Mit explizitem `event` können Treffer/Nichttreffer erklärt werden; das qualifiziert weiterhin keine Aktivierung.

Dienst-Eingang: `POST /api/code-library/service-inputs/{serviceID}` mit `{revision:serviceRevision}` gibt einmalig `path` und Bearer-`token` zurück. Nur diesen gewählten Dienst konfigurieren; Token niemals an KI senden. Erneutes Einrichten widerruft den alten Token und erzeugt eine neue Eingangsfassung. Am zurückgegebenen Pfad `POST {id:externalID,event:"name",text:"Inhalt"}` mit Authorization Bearer; gleiche ID/Inhalt innerhalb der Eingangsfassung wiederholt sicher, abweichender Inhalt 409. Nach 5.000 Meldungen je Eingangsfassung greift Backpressure. Ausdrückliche Schlüsselrotation erhält sämtliche ältere Meldungen und öffnet eine neue Kapazität; betroffene Automationen brauchen eine neue Probe und Freigabe. Insgesamt bleiben höchstens 20.000 Meldungen je Dienst gespeichert; bei voller Aufbewahrung ist ausdrückliches Aufräumen erforderlich. Gespeicherte Samples/offene Durchläufe bleiben als historische Daten erhalten, werden aber nie in die neue Fassung umgebunden. Zusätzliches explizites Aufräumen: betroffene Automationen pausieren, dann `DELETE /api/code-library/service-inputs/{serviceID}/events {revision,confirm_discard_history:true}`. Die Bestätigung warnt ausdrücklich, dass auch noch unverarbeitete ältere Meldungen endgültig entfernt werden. Aktuelle Ereigniskennungen bleiben zur sicheren Deduplizierung bis zur Rotation erhalten. Gelöschte historische Quellen sind in alten Läufen nicht erneut lesbar.

Remote-Eingaben speichern eine Quellen-Signatur (Kalender einschließlich ETag und Inhalt). Vor KI, Ergebnisaktionen, Freigabe, Aktivierung und Anzeige wird die tatsächliche Quelle erneut geprüft; Änderungen/Löschung stoppen den Lauf. Auch der aktuelle Leser braucht zusätzlich zur ursprünglichen Ausführungsfreigabe die passenden Inbox-/Dienstrechte.

Kalender werden im vorhandenen begrenzten 90-Tage-Fenster gelesen (höchstens
500 Termine). Angelegt/geändert folgt der stabilen Termin-UID, damit eine
Zeitverschiebung als Änderung gilt. Serien verwenden dafür ihre Ressourcen-ETag;
ohne diese Fassung ist Serienüberwachung ausdrücklich nicht aktivierbar.
Steht-bevor bleibt je UID/Vorkommen und fälligem Zeitpunkt dedupliziert.

Betrieb: `LUMEN_CODE_EVENTS=false` pausiert Producer/Connectorpolls und sperrt neue Starts/Aktivierung/Fortsetzen/Ingress (503), während Pause/Abbrechen erreichbar bleiben. Worker meldet `code-events-producer-paused`. Es gibt höchstens zwei gleichzeitige Connector-/Remoteprüfungen; bestehende Transportzeit- und Größenlimits gelten. Kalender-Vorlauf nutzt fällige Zeitpunkte mit gespeichertem Prüfcursor, einschließlich null Minuten und höchstens 24 Stunden Nachholen.

Praktische Grenzen des bestehenden Runners bleiben erhalten: höchstens 24
automatische Durchläufe je Nutzer innerhalb von 24 Stunden und ein offener
Durchlauf je Automation. Lokale Ereignisse werden im 15-Sekunden-Takt geprüft;
Freigaben und verzögerte Schritte überleben das Schließen der App. Dies ist
keine unbegrenzte oder sofortige Ereignisverarbeitung. IMAP liest höchstens 300
neue Header je Beobachtung; größere Rückstände verlangen erneute Prüfung statt
stillschweigend verlorener Nachrichten.
