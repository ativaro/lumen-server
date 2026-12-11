# Persönliche Remote-MCP-Verbindungen

Der gewöhnliche Lumen-Auftrag kann die vorhandenen OpenCode-MCP-Werkzeuge eines
bewusst verbundenen Dienstes verwenden. Die Werkzeugnamen, Beschreibungen und
Schemas stammen vom Dienst. Es gibt keinen Home-Assistant-Sonderweg.

Unter Einstellungen → Dienstzugänge → Remote-MCP-Verbindungen richtet der
Benutzer Endpunkt und optionale Authentifizierungsheader ein. Die Verbindung
ist persönlich; sie erlaubt dauerhaft alle veröffentlichten Werkzeuge für die
eigenen Aufträge, einschließlich angeforderter Änderungen. Dies ist eine
bewusste Dienstfreigabe, keine zusätzliche Einzelabfrage vor jedem Werkzeug.
Widerrufen oder Deaktivieren verhindert neue Aufgaben und weitere
Ergebnisannahme; bereits begonnene externe Aktionen werden nicht rückgängig.

Endpunktpfade, Query und Header bleiben mit dem bestehenden Dienstschlüssel
verschlüsselt. Die API gibt nur Ursprung, Namen, Revision und Status zurück;
auch die Bearbeitung liest Secrets nicht zurück. Die Serververwaltung kann
Dienstzugänge entschlüsseln. Ein eingeschränktes Dienstkonto ist angemessen.

Anlegen, Bearbeiten und Kontextfreigaben laufen nativ (`rust/src/code_targets_mcp.rs`);
`rust/src/tool_remote.rs` prüft die Aufträge. Beide verwenden die vorhandene Dienstablage und RLS. Die echte
laufende Aufgabe, Generation, persönliche Zuordnung, Geräteberechtigungen,
Revision und Zielzulassung werden vor Start und während der Ausführung geprüft.
Projektgespräche erhalten nur ausdrücklich unter **Projektfreigaben** ausgewählte
Verbindungen. Die Freigabe gilt pro Verbindung und Projekt ausschließlich für
die eigenen Gespräche; andere Projektmitglieder erben keinen Dienstzugang.
Aktuelle Bearbeitungsrechte, ein aktives Projekt und bei Geräten zusätzlich
`projects` werden vor und während der Ausführung geprüft. Eine Änderung der
Projektfreigaben erhöht die Verbindungsrevision und beendet laufenden Zugriff.
Bei Vault-Verbindungen ist danach eine neue Sitzungsfreigabe erforderlich;
erneute Freigaben erhalten die ausgewählten Projekte. Die IDs stehen in der
vorhandenen verschlüsselten Verbindungskonfiguration, ohne neue Datenmigration.
Eigene Code-Projekte erhalten nur die unter **Codefreigaben** ausdrücklich
ausgewählten Verbindungen. Die gespeicherte Code-Auftragsbindung und deren
aktuelle Rechte entscheiden; Projektmitgliedschaft allein erteilt keine Freigabe.
Im Modus **Planen** werden keine externen MCP-Dienste geladen. In **Bauen** erhält
OpenCode nur einen kurzlebigen lokalen Auftragszugang. Auch dauerhaft hinterlegte
Endpunkte und Header bleiben im Connector; die vorhandene Vault-MCP-Transportgrenze
prüft jedes Ziel, begrenzt Anfragen/Streams und gibt keine echten Zugangswerte zurück.
Die Code-Sandbox braucht dafür ausschließlich ihren bereits freigegebenen Brokerport.

**Hintergrundfreigaben** wählen eigene KI-Routinen ausdrücklich für Dienstaufrufe
ohne offenen Chat aus. Sie erlauben das Lesen: In einem Lauf, dem niemand zuschaut, ruft eine
Routine nur Werkzeuge auf, die der Dienst in einer Werkzeugliste als lesend ausgewiesen hat; eine
Änderung lehnt die Leitplanke ab (nichts wird gesendet, der Beleg hält den Versuch fest) und
geht als Schritt oder Vorschlag an die Person ([Lumen handelt](acts.md)). Hat der Lauf Privates der
Person und Fremdes gelesen, ruft er gar keinen Dienst mehr auf. Der bestehende
native OpenCode-Weg erhält dabei wie jeder Lauf die Lumen-Werkzeuge nach den Rechten der Person
([Werkzeuge](assistant-tools.md)) und die delegierten MCP-Dienste; ausgewählte Notizquellen und
das strukturierte Ergebnis-/Mitteilungssystem bleiben erhalten. Revision, Aktivierung beziehungsweise expliziter manueller Lauf, Konto
und ursprüngliche Gerätefreigaben werden weiter geprüft. Routinen mit festen
HTTP-Dienstquellen, Projektwächter und projektgebundene Ausführungen behalten ihren
bisherigen Weg; diese Auswahl erweitert sie nicht stillschweigend. Vault verlangt
auch hier eine gültige Sitzungsfreigabe: Ablauf stoppt den Dienstzugriff, erneuert
oder entsperrt aber nichts automatisch. Gewählte Kontext-IDs bleiben beim Erneuern
erhalten. Ein angenommener Code-/Routine-Auftrag ist weiterhin dauerhaft und wird
durch Browser-Schließen oder Browser-Logout nicht allein abgebrochen. Ein Logout
der freigebenden Vault-Sitzung beendet dagegen deren geheimen Connector-Zugang.

## Programme auf deinem Rechner

Ein MCP-Programm, das über die Standardeingabe spricht, trägst du am Rechner in Lumen Desktop unter
Serververbindung → „Programme für Lumen…“ ein. Unter Dienstzugänge wählst du dann „Programm auf deinem Rechner“. Die
Verbindung ist ein gewöhnlicher Dienst: dieselben Rechte, Projekt-, Code- und Hintergrundfreigaben, Belege und Grenzen
(120 Sekunden und 1 MiB je Antwort; die Engine wartet 130 Sekunden auf diese Antwort). Sie braucht keine
Zielzulassung, denn der Server wählt nirgends hin. Eingetragene
Programme laufen ohne Abschottung mit deinen Rechten; in einem Gespräch, dem du zuschaust, nutzt Lumen sie ohne
„Einmal erlauben“.

Der gekoppelte Desktop fragt ausgehend nach Arbeit (`/bridge/programs/poll`, bis 25 Sekunden offen) und antwortet
einmal (`/bridge/programs/reply`), beides nur mit seinem Gerätezugang; `GET /api/services/mcp/programs` nennt, was die
eigenen Rechner anbieten. Das Postfach liegt im Arbeitsspeicher der einen API (`rust/src/mcp_desktop.rs`); nichts wird
gespeichert oder wiederholt. Fragt der Rechner seit einer Minute nicht oder nennt er das Programm nicht mehr, erhält
der Lauf einen Fehler, ohne dass etwas gesendet oder ein Beleg begonnen wird; der Lauf und seine anderen Verbindungen
gehen weiter. Ein widerrufener Rechner wird keinem Lauf mehr angeboten. Derselbe Name, am Rechner neu eingetragen, ist
ein neues Programm und wird neu gewählt. Ein Programm kann nicht das Haus von „Lumen handelt“ sein.
`lumen_vault_mcp_status` nennt, ob der Rechner gerade verbunden ist.

Gespeichert ist die Verbindung als eigene Art (`desktop_mcp`, Ursprung `desktop://<Gerät>`), ohne Migration: Ein Release
ohne Programme bietet sie keinem Lauf an und zeigt sie unter den Dienstzugängen als gesperrten Zugang ohne Aktionen.

### Browser

Für Brave oder Chrome eignet sich Googles `chrome-devtools-mcp` am laufenden Browser. Im Browser unter
`brave://inspect/#remote-debugging` (Chrome: `chrome://inspect/#remote-debugging`) die Fernsteuerung einschalten und am
Rechner eintragen, mit dem eigenen Datenordner (`brave://version`, Profilpfad ohne den letzten Teil):

```json
{"brave":{"command":"npx","args":["-y","chrome-devtools-mcp@1.15.0","--autoConnect","--userDataDir=/home/DU/.config/BraveSoftware/Brave-Browser","--no-usage-statistics","--no-performance-crux","--screenshotFormat=jpeg","--screenshotMaxWidth=1280"]}}
```

`--screenshotFormat=jpeg --screenshotMaxWidth=1280` bleiben stehen: Ohne begrenzte Breite werden Fotos größer als 1 MiB
und nicht übertragen, und ein Foto eines Tabs im Hintergrund blieb in der Probe ohne Antwort. Verlangt das Modell höchste
Qualität, kann ein Foto trotzdem zu groß sein; der Rechner meldet das als Fehler. Als lesend weist das Programm nur
wenige Werkzeuge aus, nicht das Lesen einer Seite: Eine Routine ohne Zuschauer kann damit keine Seite lesen. Geprüft ist
der Weg mit Brave 1.100.59 ohne Fenster; die Rückfrage im sichtbaren Browser nicht.

## Externes Ereignis als Start einer KI-Routine

Eine eigene Routine kann den Auslöser **Externes Ereignis** haben (`trigger:"external"`).
Damit startet ein Dienst außerhalb von Lumen, etwa eine Home-Assistant-Automation, einen
Lauf. Zusammen mit einer Hintergrundfreigabe kann die Routine anschließend über die
verbundenen Dienstwerkzeuge lesen; Schalten im Haus ist ein Schritt mit `lumen_act` nach der
Stufe des Bereichs Haus. Es gibt auch hier keinen Home-Assistant-Sonderweg.

`POST /api/routines/{id}/event-key` mit `{revision}` erzeugt für die gespeicherte Routine
einen Schlüssel und gibt einmalig `{url,token,authorization:"Bearer"}` zurück. Gespeichert
wird nur der SHA-256 des Schlüssels (`routine_event_inputs`, Migration
`201_routine_event_inputs.sql`, rein additiv). Erneutes Erzeugen ersetzt den bisherigen
Schlüssel; `DELETE` auf demselben Pfad entzieht ihn. Die Routinenliste meldet nur
`event_key:true|false`.

Der Dienst sendet `POST {url}` mit `Authorization: Bearer <Schlüssel>` und einem
JSON-Objekt von höchstens 4.096 Bytes: `{"id":"…","event":"…","data":…}`. Alle Felder
sind optional; andere Felder werden abgelehnt. `event` und `id` haben höchstens 160
Zeichen. Eine wiederholte `id` startet keinen zweiten Lauf (Antwort `duplicate:true`).
Die Route kennt weder Cookie noch Sitzung. `event` und `data` stehen als JSON unter der
gespeicherten Anweisung und sind dort ausdrücklich als Daten gekennzeichnet, nicht als
Anweisung oder Berechtigung. Quellen, Dienstfreigaben und Hintergrundfreigaben bleiben
die der Routine.

Antworten: `202 {"accepted":true,"duplicate":false}` für einen neuen Lauf. Ein falscher
oder entzogener Schlüssel, eine unbekannte, pausierte oder auf einen anderen Auslöser
umgestellte Routine und ein inaktives Konto erhalten dieselbe Antwort `401`; es startet
nichts. `429` mit Grund, wenn die Routine noch läuft, nach sechs
automatischen Starts in fünf Minuten (dieselbe Burst-Pause wie bei Änderungsauslösern)
oder bei ausgeschöpftem KI-Budget. Abgelehnte Ereignisse werden nicht gespeichert und
nicht nachgeholt. Der Lauf selbst ist ein gewöhnlicher Routinenauftrag in der
Kontowarteschlange (`rust/src/routine_events.rs`, `routine_jobs::external`).

Für den Besitzer hält Lumen jedes authentifizierte Ereignis mit Zeitpunkt, Namen, Daten und
Wirkung fest (`routine_events`, Migration `203_routine_events.sql`, additiv): sieben Tage,
höchstens 200 je Routine, ältere werden beim nächsten Ereignis entfernt. Wirkung ist eines
von `started`, `duplicate`, `closed` (pausiert oder anderer Auslöser), `busy`, `quiet`,
`burst`, `budget`, `invalid`, `too_large`; bei unlesbaren Meldungen werden keine Daten
gespeichert. Versuche mit falschem Schlüssel werden nicht festgehalten, und der Absender
erfährt von alledem nichts. `GET /api/routines/{id}/events` liefert dem Besitzer die
neuesten 100 mit dem Zustand des gestarteten Laufs; die Routinenliste nennt das letzte als
`event_last:{at,event,outcome}` (`routine_event_inputs.last_*`, Migration 202) und den
letzten Lauf als `last_run:{state,created}`. `POST /api/routines/{id}/event-test` mit
`{revision}` startet für den angemeldeten Besitzer einen echten Lauf mit dem Ereignis
`testereignis` über denselben Startweg (gleiche Pausen und dasselbe Budget) und antwortet
mit `{outcome}`.

In der Web-App gibt es für Routinen eine Übersicht mit den Ansichten Zeitpläne, Ereignisse
und Pausiert (`web/src/routines.tsx`), einen einzigen Ablauf zum Anlegen und Bearbeiten
(`routine-editor.tsx`: Vorlage wählen, dann eine Seite mit Start, Anweisung, Diensten mit der
vorhandenen Hintergrundfreigabe und derselben Einwilligung, jeweils per Klick;
nach dem Speichern Adresse und Schlüssel; Vorlagen sind vorausgefüllte Anweisungen für
„Lumen fragen“, keine eigene Serverlogik) und
je Routine eine Seite mit Ereignissen, Läufen und Verbindung (`routine-detail.tsx`).
„In einem Satz beschreiben“ auf der Vorlagen-Seite übergibt den Satz an ein Gespräch mit Lumen;
dort bereitet das Werkzeug `lumen_routine_prepare` die Routine pausiert vor. Es kennt dafür
neben `schedule` auch `external`, `document.changed`, `file.created`, `mail.received` und `chat.message` (`trigger`; bei `mail.received`
mit `senders` nur für Mail von diesen Absendern, bei `chat.message` mit `chat_id` für einen Chat der Person und optional `senders`
und `words`, siehe `code-automation.md`). Eine so
vorbereitete Ereignis-Routine hat noch keinen Schlüssel; der Besitzer erzeugt ihn auf der Seite
der Routine.

Grenzen: Ein Ereignis von außen trägt keine Lumen-Auslöserkette. Eine Rückkopplung über
den Dienst (Lumen schaltet, der Dienst meldet das als neues Ereignis) wird deshalb nicht
als Schleife erkannt, sondern nur durch Burst-Pause und KI-Budget begrenzt; der Dienst
sollte eigene Aktionen von Lumen nicht zurückmelden. Häufige Ereignisse filtert der
Dienst vor dem Senden. In der Ruhezeit von Lumen Notification wird ein Ereignis angenommen; nur die Meldung des Laufs wartet bis zu ihrem Ende.

Beispiel Home Assistant (`configuration.yaml`, Schlüssel am besten über `secrets.yaml`):

```yaml
rest_command:
  lumen_ereignis:
    url: "https://LUMEN/api/routine-events/ROUTINE-ID"
    method: POST
    headers:
      authorization: !secret lumen_ereignis_bearer   # Inhalt: Bearer <Schlüssel>
    content_type: "application/json"
    payload: '{"event":"haustuer_offen","data":{"zustand":"{{ states(''binary_sensor.haustuer'') }}"}}'
```

Eine Verbindung, die in der App **Infrastruktur** als System eingetragen ist, ist die Ausnahme von
„alle veröffentlichten Werkzeuge“: Über sie gehen in jedem Auftrag nur Werkzeuge, die der Dienst als
lesend ausweist ([Infrastruktur](infrastructure.md)). Aufträge aus dieser App erreichen außerdem nur
die dort eingetragenen Verbindungen. Für alle anderen Verbindungen gilt das Obige unverändert. Was
ein Dienst antwortet, auch mit einer Fehlermeldung, zählt als fremder Inhalt: Danach gilt für die Web-Werkzeuge die
Abfluss-Leitplanke ([assistant-tools.md](assistant-tools.md), „Outflow guard“). Ändernde Aufrufe
eines Dienstes nach gelesenem Fremden schränkt sie nicht ein; das gehört zu den Stufen für
Schreibwerkzeuge.

Lernläufe erhalten keine privaten Dienstverbindungen. `rust/src/tool_remote.rs` bindet die geprüfte Konfiguration;
`rust/src/engine_process.rs` übergibt sie an den normalen OpenCode-MCP-Client. Seine
Alias-Werkzeuge sind gezielt erlaubt, eingebaute Shell-/Dateiwerkzeuge bleiben
gesperrt. `lumen-service-access` befähigt das Modell zu Ermittlung, Aktion und
Ergebnisprüfung, statt einen Ablauf vorzugeben.

Die administrative Ursprungsliste ist eine Einrichtungs- und Vertrauensgrenze.
Sie behauptet keinen IP-gepinnten HTTP-Proxy: Landlock begrenzt TCP-Ports,
nicht Zieladressen. Der freigegebene MCP-Dienst selbst muss vertrauenswürdig
sein. HTTP erfordert ausdrückliche Einwilligung; es verschlüsselt Inhalte nicht.
SDK 1.32.0 verhindert die bekannte Weitergabe von Headern/Sitzungen/Inhalten
an fremde Redirect-Ursprünge. OpenCode behält seinen üblichen Transport.

Remote-MCP unterstützt gespeicherte Header sowie eine normale interaktive OAuth-Anmeldung.
Unter Dienstverbindungen „Beim Dienst anmelden (OAuth)“ wählen, speichern und
den Anmeldelink öffnen. Das gepinnte Python-MCP-SDK übernimmt Discovery,
Registrierung, PKCE, State-/Issuer-Prüfung und Tokenaustausch. Tokens und Clientdaten
liegen verschlüsselt im bestehenden persönlichen Dienstzugang; Ablauf und
Erneuerungsendpunkt bleiben über Prozessneustarts erhalten. Auch entdeckte
OAuth-Ursprünge benötigen die administrative Zielzulassung.

Die Anmeldeantwort gehört zur ursprünglichen, weiterhin gültigen Browsersitzung.
Abmeldung, Ablauf, andere Sitzung, geänderte Verbindung oder Widerruf verhindern
den Abschluss. Die Bearbeitungsansicht und das Modell erhalten keine Tokens.
Eine erneute Anmeldung ist sichtbar; unklare Werkzeug-Schreibaufrufe werden nicht
automatisch erneut gesendet. Diese Integration wurde mit einem repräsentativen
OAuth-Dienst geprüft und behauptet nicht Unterstützung jedes Anbieterverfahrens.

API und Worker starten keine lokalen Programme (die eigenen laufen auf dem Rechner, siehe oben). Für ausdrücklich
ausgewählte SSH-stdio-Programme im Code-Projekt gilt [die Ausführungsanleitung](../deploy/code-execution.md).
Maximal 16 aktive Verbindungen und 50
Dienstzugänge; unveränderte Bearbeitung lässt geheime Werte durch Auslassen
bestehen. Bestehende HTTP-Dienste und Vault-Freigaben bleiben eigene Routen.
Es ist keine allgemeine Zusage, dass sämtliche Desktop-Systemwerkzeuge oder
jede Routine nun auf dem Server verfügbar sind.

Der Engine-Build ist unter `deploy/engine/build-engine.py` mit dem vollständigen
Quellpatch und gepinnten Eingaben hinterlegt; `deploy/Dockerfile` baut ihn in
einer eigenen Stufe. Die qualifizierte Zielplattform ist Linux x64. Für ein
Release werden der gemessene Binärhash und die Sicherheits-/Kompatibilitäts-
proben des konkreten Artefakts zusätzlich geprüft.
