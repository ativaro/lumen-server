# Lumen Audio Studio: gebundene Desktop-App

Quellstand 21.10.2026. Noch kein Installations- oder Produktionsbeleg.

- Die eigene App-Anmeldung heißt `audio`, nutzt `media` und öffnet `?app=media&presentation=desktop`.
  Sie gibt keine allgemeinen Files-/Tasks-, Verwaltungs- oder anderen App-Routen frei.
- Aufnehmen/Dateiauswahl verwenden dieselbe Server-Media-Ansicht. Native Mikrofonberechtigung
  und Dateiauswahl gehören zum getrennt geprüften Host. Kein Modell wird automatisch installiert.
- Der rohe Upload unter `/api/media/recordings` bleibt bei 64 MiB, verwendet den vorhandenen
  globalen Uploadslot, das schon konfigurierte separate Processingvolume (`LUMEN_COMPOSE_SCRATCH`)
  und Files-Publikationsjournal. Kein Systemdisk-Fallback. Die Cookie-/Gerätefreigabe wird
  vor und nach den tatsächlichen Schreibschritten geprüft. IDs dienen dem begrenzten Replay.
- Aufnahme-Metadaten und Range-Inhalte werden nur über typisierte Media-Routen gelesen.
  Tatsächliche Drive-/Photos-/Artifact-Freigaben gelten weiterhin.
- Audio-Aufträge laufen über vorhandene Producer/Worker. Ihre unveränderlichen Receipts
  binden Originalgerät, Freigaberevision, Eingaben und Aufnahmeversion. Sie dürfen nach
  Schließen/Abmelden weiterlaufen; widerrufene oder geänderte Rechte verhindern Verarbeitung
  und Veröffentlichung. Ausgewählte Live-Quellen behalten Freigabe- und Versionsprüfungen.
- Ergebnisse/Abbruch erscheinen im bestehenden Detaildialog innerhalb Audio Studio.
  Die normale Browser-Navigation bleibt erhalten. Abgelaufene einzelne Quellen machen
  nicht die gesamte eingebettete Aufgabenliste unbenutzbar.
- `lumen_media_script`, `lumen_media_transcribe` und `lumen_media_speak` nutzen dieselben
  Producer und Grants. Der normale `lumen-audio`-Skill ist discoverable; Lernskills bleiben
  unverändert. Die Tools starten weder Mikrofon noch Wiedergabe und warten nicht auf ein
  weiteres Modell, während sie selbst den Worker belegen.
- Native Entwurfs-Hooks akzeptieren ausschließlich gebundene Text-/Kontextdaten und
  Aufnahme-UUIDs, niemals lokale Pfade, URLs oder Tokens. Sie starten keine Verarbeitung.
  Aktive Aufnahmen, abgelehnte Übernahme und neuere Eingaben bleiben erhalten.

Gezielte Gegenprüfung: echte PostgreSQL-/Storage-/Worker-/HTTP-MCP-Tests mit synthetischen
Konten und zwei Dateisystemen; bestehende Desktop-Session-/Mobile-Audio-Verträge; Browserweg
mit gemockten API-Antworten für Upload, Vorbereitung, Ergebnis/Polling und Entwurfserhalt.
Vier Themes und schmale Ansicht verwenden die bestehenden Panorama-Abstände/Bausteine.
Keine Aussage über echte Inferenz, Hardware-Mikrofon oder installierten nativen Host.

Audio-Inhalte werden unter `/api/media/records` pro Konto gespeichert. Die API liefert
stabile IDs, exaktes Create-Replay, Revision-CAS, Papierkorb und Wiederherstellen; Speichern
startet keinen LLM-Auftrag. Titel/Revision und Payload-Pointer sind kleine SQL-Metadaten,
Text und ContextRefs liegen als geprüfte unveränderliche JSON-Fassung auf dem eingerichteten,
budgetierten `app_data`-Store. Ein fehlender/voller Store wird nicht lokal ersetzt.

`GET /api/media/sources/{id}?kind=note|file|conversation` liefert für eine explizit ausgewählte
Identität nur aktuelle grantgeprüfte ContextRef-Metadaten. Der Native Host kann damit einen
bekannten Note-ID auf dessen tatsächliche Revision auflösen. Keine allgemeine Documents-Route
oder implizite Inhaltsfreigabe wird geöffnet. Quellen-Titel in einem gespeicherten Entwurf
sind Metadaten; bei tatsächlicher Skripterstellung gelten die aktuellen Source-/AI-Freigaben.

Der Web-Editor kann gespeicherte Inhalte laden, ändern, wieder öffnen und aus dem Papierkorb
wiederherstellen. `?app=media&record=UUID` und die gebundene Native-Referenz `app=media`
öffnen denselben Inhalt. Der getrennte Native-Capture-Schnitt muss diese persistente API
verwenden; ein bloßer JS-Entwurf ersetzt keinen gespeicherten Agenda-/Radio-Bestand.

Grenze: für diese Audio-Devicewege gelten `media` und `tasks`; byte-/quellbezogene Rechte
kommen konkret hinzu. Task-Opt-out wird nicht durch eine geliehene Browseridentität umgangen.
Die Native-Host-Capture-/Dateiauswahl-/Mikrofon-Abnahme ist ein getrennter Installationsbeleg.
