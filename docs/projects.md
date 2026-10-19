# Lumen Projekte auf dem Server

Die Desktop-Ansicht ist das Vorbild: Projekte → Vorhaben → Aufgaben, mit einer
Navigation links, Aufgaben in der Mitte und einem Detailbereich rechts.

Lumen-Projekte sind Sammlungen vorhandener Inhalte, keine Arbeitsräume und keine
neue Zugriffsgrenze. Bestehende technische Speicher-/ACL-Identitäten bleiben als
Kompatibilität erhalten; Projektmitgliedschaft erteilt keinen Zugriff auf private
Originale. Notizen, Dateien und bisherige Aufträge bleiben erhalten. Projekt, Vorhaben und
Aufgabe bekommen eigene Notizen und ausdrücklich ausgewähltes Material.
Aufgaben unterstützen Ziel, Abhängigkeiten, manuelle Erledigung sowie Analyse-
und Rechercheaufträge über den bestehenden Server-Worker. Ergebnisse bleiben
als einzelne Aufträge erhalten. Der Aufgabentyp Automation wiederholt Analyse
oder Recherche direkt im Projekt über den vorhandenen Server-Zeitgeber.

Abnahme: Hierarchie anlegen und nach Neuladen bearbeiten; Notizen/Material auf
allen Ebenen; Leser können nichts ändern; ursprüngliche Rechte- und Speichergrenzen bleiben erhalten;
veraltete Revisionen verlieren keine Änderungen; Abhängigkeiten dürfen keine
Zyklen enthalten; archivierte Einträge und aktive Aufgaben sind geschützt;
Start und Zuordnung zum Verlauf erfolgen in einer Transaktion. Fehler lassen
Entwürfe stehen. Tastatur, Deutsch/Englisch und schmale Ansichten werden geprüft.

## Umsetzung

- Die historische Migration `054_projects.sql` verwendete Speicher-IDs; das heutige
  Collection-Modell (`102_project_collections.sql`, `105_project_identity.sql`)
  trennt Projektidentität und Rechte von diesen technischen Alt-IDs. Vorhaben und
  Aufgaben erhalten eigene stabile IDs, Revisionen und ein wiederherstellbares
  Archiv. Es werden keine vorhandenen Inhalte verschoben oder gelöscht.
- `/api/projects/{workspace}` bleibt für bestehende Aufrufer kompatibel.
  `/items`, `/items/{id}`, `/items/{id}/archive` und `/items/{id}/runs` ergänzen
  Bearbeitung und Verlauf. KI-Aufträge nutzen unverändert die bestehende Queue,
  Zugriffskontrolle, Abbruchfunktion und Ergebnisdateien.
- Quellen werden beim Start erneut geprüft. Eine im Projekt ausgewählte Kopie
  wird erst beim Start des jeweiligen Auftrags eingefroren. Die Auswahl allein
  kopiert keine Texte. Unterschiedliche Versionen derselben Quelle werden
  zurückgewiesen, statt eine Fassung still zu ersetzen.
- Die Recherche wertet bereitgestelltes Material aus. Der Server-Motor hat
  keinen Webzugriff. Desktop-Deep-Research, automatische Desktop-Synchronisation
  sind nicht Teil dieser Änderung.

## Automation

Bei einer neuen Aufgabe den Typ **Automation** wählen, das gewünschte Ergebnis
beschreiben und Analyse oder Recherche sowie das Intervall wählen: 60 Minuten,
24 Stunden oder 7 Tage. Erst speichern, dann **Automatisch ausführen** aktivieren.
**Jetzt ausführen** startet unabhängig vom Zeitplan einen einzelnen Auftrag.
Alle Läufe bleiben mit ihrem Ergebnis oder Fehler im Aufgabenverlauf erhalten.

- Migration `056_project_automation.sql` verbindet eine Projektaufgabe mit einer
  bestehenden Routine. Es gibt keinen zweiten Scheduler. Projekt-Automationen
  werden ausschließlich im Projekt verwaltet.
- Die Person, die aktiviert, stellt ihren Lumen-Zugang bereit. Projektleser
  dürfen den Zeitplan sehen; Bearbeiter und Manager dürfen ihn ändern. Aktivieren
  prüft die aktuelle Aufgabenrevision und ausgewählte Quellen erneut.
- Änderungen an Aufgabe, Vorhaben oder Projekt sowie Archivieren pausieren die
  betroffenen Automationen. Wiederherstellen aktiviert sie nicht automatisch.
- Offene Abhängigkeiten und laufende Aufgaben verhindern einen weiteren Start.
  Ungültiger Kontext und Ausführungsfehler pausieren die Automation mit Hinweis.
  Jeder Start prüft Rechte und Quellen und legt Auftrag und Verlauf atomar an.
- Intervalle beginnen beim Aktivieren; ausgefallene Termine werden nicht als
  Rückstand nachgeholt. Es gilt das vorhandene Limit von 24 automatischen Läufen
  pro Konto innerhalb von 24 Stunden. Automationen führen keine externen Aktionen aus.

## Prüfung

Backend: `.venv/bin/pytest -q tests/test_projects.py tests/test_project_automation.py tests/test_engine_contract.py`.
Browser: eine Playwright-CLI-Sitzung `lumen-projects-impl` öffnen, einen gebauten
Webstand auf Loopback bereitstellen und dann aus dem Repository ausführen:

```sh
LUMEN_PLAYWRIGHT_CLI=/path/to/playwright_cli.sh \
LUMEN_BROWSER_TEST_URL=http://127.0.0.1:18749 \
node scripts/check_projects_browser.cjs
```

Der Browsercheck verwendet synthetische API-Antworten und prüft den gesamten
Bedienablauf einschließlich Fehler, Konflikt, Archiv, Leserolle, Deutsch/Englisch
und Breiten 320/768/1024/1440. Die Backend-Tests verwenden die Testdatenbank und
prüfen die echte Speicherung, RLS, Abhängigkeiten, Quellenauswahl und die atomare
Zuordnung des gestarteten Auftrags. Screenshots liegen in `output/playwright/`.

## Lokal verifiziert am 6. Oktober 2026

Ausgeliefert wurde Commit `521d319` aus einem unveränderlichen Git-Export.
Backend und Web wurden als getrennt benannte Images gebaut und ihre Dateihashes
gegen den geprüften Export verglichen. API und Worker verwenden
`lumen-server-projects:521d319`, Web `lumen-server-web-projects:521d319`.

- Gesamte Backend-Suite: **156 bestanden, 6 optionale Tests übersprungen**.
- Projektprüfungen: 5 bestanden, einschließlich unverändertem MCP-Gerätevertrag.
- TypeScript/Vite-Build und Ruff bestanden. Vite meldet weiterhin den vorhandenen
  Hinweis zu großen Hauptbundles.
- Browser: vollständiger synthetischer Bedienablauf, Fehler-/Konflikterhalt,
  Quellenvererbung, Archiv/Wiederherstellen, Leserolle, DE/EN und vier Breiten.
- Installierter HTTPS-Pfad: Projekt/Vorhaben/Aufgaben, Notizen, manuelle
  Erledigung, Abhängigkeiten, dauerhafter Start, Wiederholung derselben Anfrage,
  Abbruch, Ergebnisverlauf, Versionskonflikt, Archiv und erneutes Lesen.
  Dafür erzeugte Testdaten wurden anschließend entfernt. Modellqualität wurde
  dabei nicht neu bewertet; der synthetische Auftrag wurde bewusst abgebrochen.
- Index, JavaScript und CSS über HTTPS stimmen bytegenau mit dem geprüften
  Build überein. API gesund, Worker und Web laufen.

Lokale Nachweise: `.runtime/projects-tests-release.log`,
`.runtime/projects-browser-release.log`, `.runtime/projects-live-check.log`,
`.runtime/projects-image-hashes.json`. Vor der Migration wurde ein Datenbankdump
angelegt; die vorherigen Images stehen in `.runtime/projects-previous-images.json`.
Die Migration ist rein ergänzend, bisherige Inhalte wurden nicht geändert.

### Automation ergänzt am 6. Oktober 2026

Lokal installiert: `525eca5`, API/Worker `lumen-server-project-automation:525eca5`
und Web `lumen-server-web-project-automation:525eca5`. Gebaut aus einem Git-Export;
laufende Images, Backend-Dateien sowie über HTTPS ausgelieferte HTML-/JS-/CSS-Dateien
wurden gegen diesen Stand geprüft. Datenbanksicherung und vorherige Image-IDs
liegen in `.runtime/project-automation-before-rollout.dump` und
`.runtime/project-automation-previous-images.json`.

- Gesamte Backend-Suite: **164 bestanden, 8 optionale Tests übersprungen**.
  Darunter wiederholte Läufe mit vollständigen Ergebnissen, Fehlerpause,
  Abhängigkeiten, konkurrierende Bearbeitung, Rechte, Quellenrevisionen und der
  unveränderte strukturierte Ergebnisvertrag für gewöhnliche Routinen.
- TypeScript/Vite und Ruff bestanden; der bekannte Vite-Bundlegrößenhinweis bleibt.
- Browser: Automation anlegen, Analyse/Recherche und Intervall auswählen,
  aktivieren, pausieren, durch Bearbeitung pausieren; DE/EN und 320/768/1440 px.
- Installierter HTTPS-Pfad: zwei Läufe durch den echten Hintergrundzeitgeber,
  getrennte Einträge im Projektverlauf, Pause verhindert weitere Starts,
  Intervalländerung pausiert, Revisionskonflikte und einmaliger manueller Start.
  Modellaufrufe wurden dabei vor Ausführung abgebrochen; die vollständige
  Ergebnisverarbeitung wurde mit kontrollierten Antworten in der Testsuite geprüft.
  Sämtliche dafür angelegten Testdaten wurden entfernt.

Nachweise: `.runtime/project-automation-full.log`,
`.runtime/project-automation-browser.log`, `.runtime/project-automation-live-check.log`
und `.runtime/project-automation-image-hashes.json`.

## Desktopabgleich

Seit dem Ausbau vom 7. Oktober 2026 gibt es einen explizit aktivierbaren nativen
Abgleich: Gerätefreigabe **Projekte synchronisieren**, danach Lumen Projekte →
**Serverabgleich**. Eigene Serverprojekte werden automatisch übernommen; bestehende
lokale und geteilte Projekte werden bewusst verbunden. Beide Seiten verwenden
stabile IDs und Revisionsvergleiche. Gleichzeitige Änderungen bleiben als Konflikt
erhalten. Pausieren behält lokale Kopien, aktiviert aber keine lokale Ausführung
servergebundener Automationen. Details/Grenzen: [Drive und Desktopabgleich](drive-sync.md).

### Explizite Dokument- und Gesprächsquellen

Projektfragen und der gemeinsame Kontextwähler verwenden `server/context.py`.
Notizen müssen für KI freigegeben sein. Dateien verwenden einen gemeinsamen
Textleser: UTF-8-Text/Markdown/JSON/CSV, DOCX/PPTX/XLSX und ihre Makrovarianten
(nur gespeicherter Text), PDF mit Textebene. Absätze, Folien, Tabellenzellen und
PDF-Seiten werden beschriftet. Datei-ID, Version und SHA-256 werden als Beleg
mitgeführt. Makros, Formeln und externe Beziehungen werden nie ausgeführt.
Bilder ohne OCR, eingebettete Bild-/Diagramminhalte und allgemeine Binärformate
werden dadurch nicht zu Textquellen. Ein darstellbares Dokument ist nicht
zwangsläufig vollständig als Text erschlossen.

`POST /api/context/capability` prüft ausschließlich Metadaten, aktuelle Rechte,
Version, Typ und Größe (`readable:null`). Erst `/api/context/preview` liest Text;
Fehler wegen fehlender Textebene, Verschlüsselung, Übergröße oder beschädigtem
Archiv werden sichtbar zurückgegeben. `/api/context/sources` paginiert die
aktuell verfügbaren Quellen. Die bestehenden vier ContextRef-Felder
`id,kind,revision,mode` bleiben erhalten; zusätzlich ist `kind:conversation`
möglich. Dabei ist `id` die ausdrücklich gewählte abgeschlossene Task-/Turn-ID,
nicht die ID eines ganzen Verlaufs. Der Beitrag enthält die Originalfrage und
als frühere KI-Analyse gekennzeichnete Antwort, mit Rollenbeleg und Digest.
`tasks.context_revision` wird auch dann erhöht, wenn Fortschrittsausgaben Text
ändern, ohne die bisherige Task-Operationsrevision zu erhöhen.

Rechte, Empfängerkreis, KI-Freigabe und Quellversion werden vor und nach dem
Lesen geprüft. Projektmitgliedschaft gibt keinen Zugriff auf private Verläufe.
Referenzen bleiben revisionsgebunden; ausdrücklich bestätigte Kopien behalten
wie bisher ihre gespeicherte Fassung. Pro Auswahl höchstens20 Quellen und
60.000 Textzeichen. Dokumentparser laufen ohne Dienstzugangsdaten in getrennten
Prozessen:8 Sekunden Wandzeit,5 Sekunden CPU; Office384MiB RAM,64MiB Archiv,
10.000 ZIP-Einträge,8MiB je XML-Teil und32MiB XML insgesamt; PDF512MiB RAM,
10MiB und100 Seiten. Nur ein schwerer Parser pro Datenbank läuft gleichzeitig.
Eine Auswahl beginnt nach14 Sekunden keine weitere Quelle (ein bereits
laufender Parser hat höchstens8 weitere Sekunden). Kein neuer Index oder
Embeddingdienst wird eingeführt; Inhalte werden aus der gewählten Fassung gelesen.

### Dauerhaft verknüpfte Drive-Ordner und Weblinks

Quellen können auf Drive-Ordner verweisen. Nur vorhandene autorisierte
Drive-UUIDs sind erlaubt, keine lokalen Pfade. Die Verknüpfung bleibt bestehen;
bei der nächsten Auswahl erscheinen aktuelle Dateien einschließlich Unterordnern
(bis32 Ebenen), die für jede Frage ausdrücklich einzeln gewählt werden.
`GET /api/context/folders/{id}/sources?revision=N` liefert paginierte Datei-Refs
und Fähigkeiten, keinen Inhalt. Neue Dateien werden einem früheren Auftrag
nicht still hinzugefügt. Verschobene, entzogene oder geänderte Quellen müssen
neu ausgewählt werden.

`POST /api/project-collections/{id}/web-links` speichert UUID, Titel und einen
HTTP-/HTTPS-Link ohne Zugangsdaten. Hinzufügen lädt nichts aus dem Netz; ein
Weblink allein ist kein gelesener KI-Beleg. Diese Materialien behalten ihre
Originalrechte. Entfernen einer Zuordnung löscht keine Quelldatei.

Alte `/bridge/projects/{id}`-Clients sehen weiterhin exakt die fünf früheren
Linkarten und `{kind,resource_id}`. Ihr Bulk-Replace bearbeitet ausschließlich
diese Menge; neue Ordner-/Weblink-Zuordnungen bleiben erhalten. Der gemeinsame
Revisionsvergleich schützt konkurrierende Änderungen; identische Wiederholungen
erhöhen die Revision nicht. Neue Quellen benötigen Migration115; Code- und
Drive-Verbraucher werden im gemeinsamen Integrationskandidaten geprüft.
