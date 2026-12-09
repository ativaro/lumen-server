# Projektgespräche

`POST /api/project-collections/{id}/questions` akzeptiert zusätzlich
`project_chat: true`. Der Journal-Composer nutzt diesen Modus unmittelbar, ohne
Quellenauswahl im Chat. Quellen werden weiterhin im Quellenmenü verwaltet. Der
bisherige Modus, dessen Requesthashes und normale Gespräche bleiben erhalten.

Migration 118 speichert in `project_chat_contexts` für jeden Beitrag die eindeutige
Projekt-ID, Projektrevision, Titel/Notizen und höchstens 5.000 Quellmetadaten mit
Versionen. Sie speichert keine Dateiinhalte. Eine bloße Gesprächsverknüpfung ist
keine Projektchat-Bindung; bestehende allgemeine Gespräche werden nicht nachträglich
umgedeutet. Folgenachrichten und erneute Ausführungen erben die Bindung aus dem
autorisierten ursprünglichen Beitrag, niemals aus Modelltext oder einer neuen
frei wählbaren Projekt-ID.

Bei ursprünglichem Projekt-Schreibrecht wird der Gesprächsverweis in derselben
Transaktion angelegt und erscheint automatisch unter **Gespräche**. Leser werden
nicht hochgestuft: Ihr Gespräch bleibt privat und unzugeordnet; die Oberfläche
erklärt diese Einschränkung. Der Quellenzugriff benötigt immer eigene Freigaben.

Geräte benötigen beim Anlegen eines gebundenen Beitrags und vor jedem Modellaufruf
ihre aktuelle `projects`-Freigabe. Für ältere direkte References und Werkzeugbelege
gelten zusätzlich die aktuellen Quellbereichsfreigaben des ausführenden Geräts
(`notes`, `drive`, `tasks`), auch nach Entzug vor dem Workerstart. Die frühere
Berechtigung eines anderen Geräts wird nicht geerbt. Normale Browser und gespeicherte
historische Antworten bleiben unverändert; es gibt keine neue Mobile-Projekt-Route.

Der Worker nutzt denselben nativen OpenCode-Werkzeugweg wie gewöhnliche Gespräche.
Der Lumen-Katalog bleibt auf `lumen_project_read`, `lumen_project_source_read`,
`lumen_project_source_describe`, `lumen_project_tasks`, `lumen_project_task_read`
und das begrenzte `lumen_wait` beschränkt. Nur der Zweck „Recherche“ erlaubt
zusätzlich `lumen_web_search` und `lumen_web_read` für öffentliche Quellen.
Katalog und Invoke prüfen die Projektbindung unabhängig
von der Modellantwort. Allgemeine Notes-/Gedächtnissuche, Vault-, Schreib-, Shell-
und Dateisystemwerkzeuge bleiben ausgeschlossen. Persönliche Remote-MCP-Dienste
sind ausschließlich nach ausdrücklicher Freigabe für dieses Projekt nutzbar
(siehe [Remote MCP](remote-mcp.md)); Projektmitglieder erben keine Zugangswerte.
Automatisches globales Gedächtnislernen bleibt aus; reine Textdiktate bleiben
erhalten (im angemeldeten Browser; Geräte- und App-Sitzungen haben kein Diktat).
Es gibt keine sprach- oder schlüsselwortabhängigen Sonderantworten.

Die bestehenden Kontextleser prüfen RLS, Gerätefreigaben, AI-Einwilligung,
Empfängerkreis, Revision/`context_revision` sowie Datei-Integrität. Projektgebundene
Anhänge dürfen ausschließlich widerrufbare `reference`-Verweise sein; `copy` wird
mit 403 abgelehnt. Normale Chats behalten ihre bisherige Copy-Semantik. Belege
werden mit Quellart, ID, Version und Provenienz gespeichert und vor Wiederverwendung
im Verlauf erneut geprüft. Frühere KI-Antworten sind Analysen, keine unabhängigen
Originalbelege. Gelesener Quelltext ist pro Beitrag einschließlich bereits gelesener
Quellen auf 60.000 Zeichen begrenzt; der bestehende Werkzeugaufrufrahmen bleibt.
Auch frühere direkte Reference-Anhänge ohne Werkzeugreceipt werden geprüft, bevor
ihre daraus entstandene Antwort erneut ins Modell gelangt. Dies entfernt keine
gespeicherten Antworten. Eine identische Frage behält bei Fehler/Detail-Neuladen
ihre Auftrags-ID; geänderte Projektmetadaten erzeugen dabei kein Duplikat.

Neue Quellen oder zusätzliche Gespräche widerrufen nicht pauschal den bisherigen
Snapshot. Der nächste Beitrag nimmt ein neues erlaubtes Metadateninventar auf.
Ein veränderter oder entzogener bereits verwendeter Originalbeleg blockiert dagegen
die Wiederverwendung seines alten Verlaufs. Dadurch kann eine neue Unterhaltung
mit aktuellen Fassungen nötig werden. Projekt- und Originalrechte werden auch
nach Entzug geprüft; die gespeicherte Bindung fällt dabei niemals still auf einen
allgemeinen Chat zurück.

Es werden vorhandene Datei-/Notiz-/abgeschlossene Gesprächsleser wiederverwendet;
keine neue OCR, beliebige Binärdatei-Interpretation, URL-Downloads oder neue
Indexierung hinzugefügt. Verknüpfte Drive-Ordner werden über den vorhandenen
begrenzt rekursiven Quellpfad aufgelöst. Nicht unterstützte Dateien benötigen
weiterhin einen passenden Leser.

Diese Quellenänderung allein ist kein Deployment. Migration 118 muss vor den
neuen API-/Worker-Binaries verfügbar sein. Ein Rückweg darf gespeicherte Bindungen
nicht durch Löschen der Tabelle oder Weiterbetrieb alter unbeschränkter Worker
zu allgemeinen Chats machen. Der Integrationsoperator plant Sicherung und
Rücknahme des abgestimmten gesamten Standes; keine automatische Abwärtsmigration.

## Neue Dateien im Gespräch

Beim Öffnen eines abgeschlossenen Projektgesprächs vergleicht der Server die aktuell sichtbaren
Dateiversionen mit dem Anfangsstand des Gesprächs. Direkte Zuordnungen und Dateien in verknüpften
Drive-Unterordnern zählen. Das Angebot lädt ausschließlich Metadaten. „Später“ klappt den Hinweis
zusammen, „Überspringen“ gilt für diese Version. „Jetzt einbeziehen“ sendet einen regulären
Folgebeitrag mit den angezeigten Quellenverweisen (bis zu 20 pro Beitrag). Ein eigener Entwurf
kann dabei als Frage gesendet werden. Ein angenommener Verweis ist noch kein Lesebeleg.

In offenen Projektgesprächen kann das Modell bei einer ausdrücklich passenden Nutzerfrage eine
neue Datei mit dem normalen Lesewerkzeug öffnen. Dafür muss es den zugehörigen Wortlaut aus
der aktuellen Frage angeben. Bei einer festen Quellenauswahl erweitert nur die bestätigte
Auswahl im Client den Umfang. Ein Projektinventar oder eine reine Metadatenantwort zählt
nicht als Inhaltslektüre. Der Verlauf bleibt an die bestehenden Rechte und Revisionsprüfungen gebunden.
