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
allen Ebenen; Leser können nichts ändern; fremde Arbeitsräume bleiben gesperrt;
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
