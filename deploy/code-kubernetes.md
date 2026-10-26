# Lumen Code auf Kubernetes

Die gleiche Projektlaufzeit wie bei Docker verwendet reguläre Pods. Keine
verschachtelte Containerlaufzeit, Host-Sockets, privilegierten Pods, Unconfined-
Profile oder Änderungen an den Nodes. Ein CNI mit NetworkPolicy-Unterstützung
und ein Kernel mit Landlock ABI6+ sind erforderlich.

`code-kubernetes-rbac.yaml` im bestehenden Lumen-Namespace anwenden. Nur der
vertrauenswürdige Code-Controller erhält dieses ServiceAccount über ein explizites
projiziertes Token-Volume unter `/var/run/secrets/kubernetes.io/serviceaccount`.
Podweite automatische Token-Mounts bleiben aus. Weder API/Worker noch Projektpods
erhalten diese Zugangsdaten. Die Rolle hat keine Secret-, Node-, Exec- oder
Clusterrechte. Pod-Erstellrechte sind dennoch Verwaltungsrechte im Namespace;
die festen Vorlagen im Controller gehören zur Vertrauensgrenze.

Der Controller bleibt neben API/Worker in deren Pod, damit der bestehende lokale
Aufgabenbroker privat bleibt. Die Podlabels enthalten `lumen-code-controller: 'true'`.
Der Controller hat folgende Betreiberkonfiguration:

- `LUMEN_CODE_BACKEND=kubernetes`
- `LUMEN_CODE_EXECUTION_IMAGE`: derselbe unveränderliche Laufzeit-Digest wie im Controller.
- `LUMEN_CODE_NAMESPACE`: `metadata.namespace` aus der Downward API.
- `LUMEN_CODE_NODE_NAME`: `spec.nodeName` aus der Downward API, wenn das bestehende
  Daten-PVC nur auf einem Node gleichzeitig eingebunden werden darf. Der normale
  Scheduler berücksichtigt dabei weiterhin Ressourcen und Nodebedingungen.
- `LUMEN_CODE_POD_UID` und `LUMEN_CODE_POD_NAME`: `metadata.uid`/`metadata.name`
  aus der Downward API. Projektpods gehören diesem Controller-Pod; bei dessen
  Entfernung räumt Kubernetes sie automatisch ab, bevor die Daten auf einem
  anderen Node wieder verwendet werden. So blockiert kein verwaister Projektpod
  den Umzug eines RWO-Volumes.
- `LUMEN_CODE_PVC`: Name des bestehenden App-Daten-PVC im selben Namespace.
- `LUMEN_CODE_ROOT=/code-projects`, dort ausschließlich dessen Unterpfad `code-projects`
  einbinden; `LUMEN_CODE_STORAGE_SUBPATH=code-projects`.
- `LUMEN_CODE_INSTALLATION`: eindeutige Installationskennung für eigene Ressourcen.
- `LUMEN_CODE_IMAGE_PULL_SECRET`: falls nötig, vorhandenes Registry-Pull-Secret.
  Es wird vom Kubelet benutzt und nicht in Projektcontainer eingebunden.
- `LUMEN_CODE_RESOURCES`: JSON mit den Schlüsseln `engine`, `build` und `plan`. Jeder Wert
  enthält die normalen Kubernetes-Requests/-Limits für diese Containerart, passend
  zur tatsächlich vorhandenen Serverkapazität. Es wird keine Projektanzahl begrenzt;
  die vom Betreiber zugewiesene Serverkapazität bleibt maßgeblich.
- `LUMEN_CODE_RUNTIME_TOKEN_FILE=/runtime-key/token`: nur den vorbereiteten
  Unterordner `code-runtime` schreibgeschützt einbinden, keine übrigen Serverdaten.

Das vorhandene `server.code_runtime_auth.prepare` bereitet beide Unterordner und
0600-Berechtigung vor. Die Dateien sind Teil der App-Datensicherung. Projektpods
bekommen ausschließlich working/, im Build- oder RO-Planmodus, und entweder das
aktuelle private Gesprächsprofil oder eigene Shell-Verzeichnisse. Keine anderen
Projekte, gespeicherten Git-Repositories oder Serverdaten werden eingebunden.
Netzwerkregeln trennen Projekte voneinander; explizite TCP-Freigaben gehen über
den Controller, nicht über den Modellaufruf. Brokerberechtigungen bleiben an
Auftrag, Quellenrechte und Widerruf gebunden.

Ein Controller-Neustart beendet verwaiste eigene Ausführungen, erhält Dateien und
native Gesprächsprofile und startet sie beim nächsten Öffnen neu. Laufende Prozesse
werden nicht als über einen Serverneustart hinweg fortgesetzt dargestellt. Beim
Archivieren eines Projekts werden dessen Prozesse beendet. Ein Restore muss App-
Daten und Datenbankschema konsistent wiederherstellen; ein alter Worker darf keine
neuen nativen Code-Aufträge übernehmen. Die bestehenden Release-/Rückwegregeln gelten.

Prozessausgaben liegen ausschließlich im Projekt-PVC unter `jobs/build` und
`jobs/plan`, getrennt von Projektdateien und Gesprächsprofilen. Pro Ausführungscontainer
werden standardmäßig insgesamt 16 MiB Ausgaben/Metadaten vorgehalten. Beim Erreichen
des Betreiberbudgets werden alte beendete Protokolle entfernt und aktive Ausgaben
rotiert; der Prozess läuft weiter. Leser erhalten einen ausdrücklichen Hinweis auf
verworfene ältere Ausgaben. Es entsteht keine zweite Controller-Kopie. Alte beendete
Protokolle werden nach sieben Tagen entfernt; laufende Prozesse bleiben erhalten.
`LUMEN_CODE_LOG_BYTES` und `LUMEN_CODE_LOG_RETENTION_DAYS` steuern diese Aufbewahrung.
Die Liveansicht hält nur das jüngste Fenster im Browser; das aufbewahrte Protokoll
ist herunterladbar. Projektdateien werden dadurch weder begrenzt noch gekürzt.

`/tmp` ist in Projektpods auf 64 MiB beschränkt; Requests/Limits für
`ephemeral-storage` gehören in jede Containerressource. Der CSI-Protokollspool ist
kein Node-Systemspool. Zusätzlich normale Überwachungsjobs und Rolloutreserven im
Namespacebudget berücksichtigen, nicht nur die momentan laufenden Pods.

Git-Diffs werden in Abschnitten gelesen und können als vollständiger Patch gestreamt
werden. Es wird kein vollständiger projektbestimmter Diff im Controller gesammelt.
Git-Vorgänge lassen sich separat abbrechen; Prozessgruppen werden beendet und
private Dateien bleiben erhalten. `LUMEN_CODE_GIT_MEMORY_BYTES` begrenzt den Heap des
Git-Kindprozesses (Standard 128 MiB), nicht Dateigröße oder Projektumfang. Die
Controllerkapazität muss dazu passen; bei großen Rechenaufgaben Betreiberkapazität
anpassen. Benutzer-/Systemkonfiguration und Hooks werden weiterhin nicht geladen.
