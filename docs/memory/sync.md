# Persönlicher Gedächtnisabgleich v2

Separater Gerätevertrag mit Antwort `protocol=2`, Opt-in-Fähigkeit `memory_sync`.
Die Fähigkeit `memory` erlaubt den aktuellen kontoweiten Lesezugriff; sie erteilt
weder eine Schreib- noch eine Übernahmefreigabe.
Das persönliche Konto wird aus dem Geräteschlüssel abgeleitet, nie aus
Clientparametern. Es gibt keine Arbeitsraumauswahl; lokale Projektpfade sind ausgeschlossen.

## Gemeinsamer Gesprächskontext

`GET /bridge/memories/context?q=…` verwendet die normale Server-Gedächtnissuche,
Bestätigung und Kontoeinstellungen. Es liefert maximal sechs begrenzte Auszüge mit
Original-ID/-Revision und einen inhaltsfreien Versionshash. Private Inhalte anderer
Konten bleiben durch RLS ausgeschlossen. `POST /bridge/memories/context/validate`
prüft diesen Hash einschließlich aktueller Freigaben und Einstellungen erneut.
Korrektur, Vergessen, Entzug oder Kontowechsel machen alte Ergebnisse ungültig.

Ein gekoppelter Desktop liest diesen Bestand vor jedem Gesprächsschritt statt
des periodischen Lesespiegels. Er prüft ihn vor dem Absenden erneut und beginnt
bei geändertem Bestand eine frische Engine-Sitzung, damit zurückgezogene Inhalte
nicht aus alten Modellnachrichten wiederkehren. Nicht erreichbarer Server führt
zu einer sichtbaren Meldung, keinem stillen lokalen Ersatz. Bestehende lokale
Gedächtnis-Einträge bleiben unverändert und nach bewusstem Trennen lokal nutzbar.
Explizit lokale Werkzeuge bleiben erreichbar und als solche beschrieben.
„Server-Gedächtnis“ und Kontextquellen öffnen den gemeinsamen Servereditor.

Manuelle Speicher-/Korrekturaufträge nutzen die vorhandenen Serverwerkzeuge und
deren exakte Freigabevorschau. Automatisches Lernen ist ein separates Arbeitspaket:
der gekoppelte Leseweg startet keinen zweiten lokalen Lerner. Der freiwillige
Replikationsvertrag unten bleibt für vorhandene Offlinekopien und offene
Quittungen erhalten; er ist nicht der Gesprächskontext und wird nicht neu aktiviert.

- `GET /bridge/memories?after=0`: maximal 100 geänderte Einträge, `cursor`, `more`,
  `protocol=2`, `user_id` (kein `workspace_id`). Cursor ist die Server-Ereignisnummer;
  ein Cursor jenseits des Serverstands liefert 409 statt Änderungen zu übergehen.
- `GET /bridge/memories/{uuid}`: aktuelle Fassung einschließlich Löschmarker.
- `POST /bridge/memories/{uuid}`: `operation_id` (einmal pro lokaler Änderung),
  erwartete `revision`, `title`, `body`, `deleted`, begrenzte `metadata`.
  Wiederholte identische Operation wird quittiert, andere Nutzlast bei gleicher ID
  mit 409 abgelehnt. Antwort: `applied`, `replayed`, quittierte `revision`, `memory`.
  Bei Versionskonflikt `applied=false` und aktuelle Fassung; keine stille Überschreibung.

Gespeicherte v1-Identitäten sind reine Übergangsdaten: Der Client verifiziert
Server, Konto und Gerät und behält vorhandene Scope-Schlüssel, Cursor und offene
Operationen. Die alte interne Speicher-ID wird weder auswählbar noch in neue
öffentliche Requests übernommen. Ein Kontowechsel übernimmt keine fremde Queue.

Neue synchronisierte Einträge sind am Server **nicht** automatisch KI-freigegeben.
Auch Inhaltsänderungen entziehen die bisherige Bestätigung bis zur erneuten Prüfung.
`confirmed` ist ein Ausgabefeld und kein akzeptierter Schreibparameter. Veraltete
Clients erhalten keine neue Schreibfähigkeit. Gleiche Daten bedeuten keine neue
Berechtigung. Gelöschte IDs bleiben gelöscht; bewusste Wiederaufnahme benötigt neue ID.

Ein bewusstes Vergessen gewinnt gegen zurückkehrende Kopien. Bei einer neueren
Serverrevision liest der Client zuerst deren aktuelle Revision und sendet danach
den Löschauftrag erneut; den vergessenen Text speichert er dabei nicht erneut.
Konkurrierende Textänderungen bleiben erhalten und von der KI-Nutzung ausgeschlossen. Operationen speichern nur Hash/IDs/
Revision/Ergebnis, keine Inhaltskopien. Grenzen: 5000 IDs und 100000 Operationen pro
Konto; keine zeitbasierte Löschung von Quittungen. Kein Cloud-Embedding nötig.

Desktop bietet den freiwilligen Abgleich im bestehenden Gedächtnisprofil,
getrennte lokale KI-Freigabe und einen Vergleich beider Konfliktfassungen. Der
Connector startet den begrenzten Abgleich im Hintergrund. Zwei echte Desktop-
Speicher gegen die authentifizierte Server-API prüfen verlorene Bestätigungen,
Offline-Änderungen, beide Konfliktentscheidungen, Vergessen und Kontowechsel.
Dies bleibt ein Quell-/Teststand; Lernparität und installierter Gesamtpfad sind offen.

## Wiederherstellung eines älteren Serverstands

Ein zurückgesetzter Ereigniscursor stoppt den Abgleich sichtbar und sperrt die
Serverkopien vorläufig für KI-Kontext. „Vollständig vergleichen“ in den nativen
Abgleicheinstellungen liest alle IDs erneut. Fehlende lokale Kopien werden mit
derselben ID erneut übertragen; unterschiedliche ältere Fassungen bleiben als
Konflikt erhalten. Lokale Löschmarker gewinnen auch gegen ältere Serverrevisionen.
Quittungen, unbestätigte Operationen und lokale Daten bleiben erhalten.

Geprüft gegen echte PostgreSQL-/API-Instanzen mit zwei Desktop-Speichern: sowohl
gezielter Zeilen-Rollback als auch vollständiges `pg_dump` / `pg_restore --clean`
der separaten Wegwerf-Datenbank. Neuere lokale Fassungen bleiben als Konflikt
erhalten, nach dem Backup angelegte Einträge werden erneut übertragen, vergessene
Einträge erneut gelöscht. Produktionsdaten und produktive Sicherungen wurden nicht
angerührt. Client-Werkzeuge werden für diesen optionalen Test benötigt. Ein
physisches Volume-/WAL-Disaster-Recovery ist damit nicht geprüft.

### Historical connection choices and categories (2026-10-08)

The native notebook pairing below describes the then-current client. Current
Desktop Notes uses the server app; these retained sync contracts do not create
a second native Notes editor. Personal memory sync remains a distinct opt-in.

New pairing requests preselect every supported capability. Both the browser and
Desktop confirmation can deselect capabilities; Desktop can only reduce the
requested set. Existing devices retain their settings. On new Desktop pairing,
selected notes and personal-memory sync are configured immediately. Projects,
Drive folders, vaults and backup plans still require their existing content/target
selection; selecting the capability does not invent a destination.

Knowledge offers About you, Corrections, Guides (kind `solution`; the desktop says
Solutions until its next version), Preferences, Facts and Decisions. Filters run before pagination. Memory kind travels in both directions;
correction metadata is negotiated with `memory_categories_v1` for older servers.
Replication still does not grant AI consent or copy private project memory into
the personal account. Learning/use preferences remain separate and user-specific.
