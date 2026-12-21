# Lumen Server Personas

Unter **Einstellungen → Lumen → Persönlichkeit** stehen dieselben sechs Vorlagen wie auf dem
Desktop bereit: Lotse, Profi, Begleiter, Sparringspartner, Werkstattpartner und Kate.
Name, bevorzugter Nutzername, Auftreten, Anrede, Nähe, Antwortlänge, Direktheit,
Humor und Eigeninitiative lassen sich persönlich anpassen. Die Vorschau ist
illustrativ und benötigt keine Modellanfrage. Änderungen werden ausdrücklich
gespeichert; veraltete Bearbeitungen überschreiben keine neueren Einstellungen.

Unter dem Eingabefeld kann für ein Gespräch eine andere Vorlage gewählt werden.
Sie übernimmt die Stilmerkmale der Vorlage, behält aber Namen, Auftreten und
Anrede des Kontos. Folgefragen behalten die Auswahl; ein neues Gespräch verwendet
wieder **Meine Persona**. Ein Wechsel gilt für den nächsten Beitrag, nicht rückwirkend.

Die Einstellung gehört zum angemeldeten Konto, nicht zu einer globalen Projekt- oder Arbeitsraumauswahl.
Sie gilt ab der nächsten KI-Antwort auf diesem Server, einschließlich Projektaufgaben,
Automationen und Desktop-Gesprächen im Servermodus. Eine bereits an das Modell
gesendete Anfrage behält ihre bisherigen Anweisungen. Lokale Desktop-Personas
werden nicht automatisch übertragen. Stimme, Gedächtnis, Modelle, Werkzeugrechte
und Freigaben bleiben getrennt. Auftragsvorgaben und strukturierte Ausgabeformate
haben Vorrang vor dem Stil; „Eigeninitiative“ erteilt keine neuen Befugnisse.

## Umsetzung und Prüfung

- `058_personas.sql`: persönliche Profile mit RLS und Revisionsprüfung;
  `tasks.persona_choice` speichert nur die Vorlagen-ID, keine persönlichen Namen.
- `GET/PUT /api/persona`: validiertes Profil und zentraler Vorlagen-/Feldkatalog.
  Kein freier Systemprompt und keine Bearbeitung fremder Konten.
- Katalog (Vorlagen-IDs, Merkmale, Felder, Kate-Text), Profilauflösung, Gesprächsvorlage und
  Promptvertrag stehen einmal in Rust im Crate `lumen-persona`, den Desktop und Server teilen
  (Desktop `native/persona`, hier die geprüfte Kopie `rust/shared/persona`). `rust/src/persona.rs`
  behält Speicherung, Rechte und Routen. Der Server lädt das Profil des Auftragsautors unmittelbar
  vor der Modellanfrage.
- `.venv/bin/pytest -q tests/test_personas.py tests/test_engine_contract.py` prüft
  Kontentrennung, CSRF, Validierung, Konflikte, Gesprächsauswahl, alte Anfrage-Hashes
  und alle sechs Vorlagen durch den echten Worker mit kontrollierten Modellantworten.
- `scripts/check_personas_browser.cjs` prüft synthetische Browserabläufe mit dem
  Backend-Katalog in `.runtime/persona-catalogue.json`: Speichern/Neuladen,
  Fehler-/Konflikterhalt, Navigation mit Entwurf, Vorschau, Zurücksetzen, Folgefragen,
  Deutsch/Englisch sowie 320/768/1024/1440 Pixel.
  CLI-Sitzung: `lumen-personas`; Variablen: `LUMEN_PLAYWRIGHT_CLI` und
  `LUMEN_BROWSER_TEST_URL` (gebauter Webstand auf Loopback).

## Optionale Vorlage Kate (12. Oktober 2026)

Kate ist warm, direkt und ehrlich: kurze, hilfreiche Antworten, begründete
Einschätzungen bei passenden Fragen und Einfühlungsvermögen ohne Pathos.
Die Vorlage basiert auf den quellcodeeigenen Standardtexten aus
einem früheren Prototyp (lokaler Entwurf, nicht im Repository):

- `server/lib/subconscious/identity-engine.ts`: SOUL, VOICE und Werte.
- `server/lib/subconscious/empathy-detector.ts`: situationsgerechter Ton.
- `server/lib/subconscious/opinion-engine.ts`: relevante, begründete Standpunkte;
  verständliche Werkzeuge, praktische Ergebnisse und einfache Bedienung.
- `server/lib/subconscious/persona-boundary.ts`: Software mit Charakter,
  ohne erfundene menschliche Biografie oder Teamidentität.
- `server/lib/chat/kate-identity-contract.ts`: Assistenzname und technische
  Modellidentität unterscheiden; Providerinformationen nicht erfinden.

Die Anpassung übernimmt den Charakter, keine privaten Identitätsdateien,
Gedächtnis-Einträge, Gefühlszustände, Nutzerprofile oder Berechtigungen von Kate.
Pauschale Modell-/Lizenzurteile aus Kates Meinungsmodul werden nicht als Fakten
übernommen. Die bestehende Lumen-Promptreihenfolge bleibt maßgeblich.
Der eingestellte Assistenzname bleibt erhalten; wer „Kate“ als Namen möchte,
kann ihn unter **Persönlich anpassen → Name der Persona** eintragen.
Eigene Stilmerkmale haben Vorrang. Standard bleibt Lotse; kein Konto wird umgestellt.

`098_kate_persona.sql` erweitert nur die zulässigen Gesprächsvorlagen.
Desktop und Server verwenden denselben zusätzlichen Charaktertext ausschließlich
bei Auswahl von `kate`; die bisherigen fünf Vorlagen behalten ihren Prompt.

## Gemeinsame Kontovorgabe · 27.10.2026

Gekoppelte native Desktopanfragen lesen vor jedem Beitrag die aktuelle Konto-Persona
über `/bridge/persona` mit Gerätefähigkeit `tasks`. Gedächtnisaktivierung ist dafür
keine Voraussetzung. Dieselbe gespeicherte Vorgabe gilt damit für Web, Mobile und
Desktop. Eine neue Persona-Revision oder Gesprächsvorlage eröffnet eine frische
Engine-Sitzung, damit alter Stilkontext nicht weiterwirkt. Modell-, Quellen- und
Werkzeugrechte werden dadurch nicht geändert.

Desktop → Persona zeigt die Kontovorgabe und öffnet ihre vorhandenen Servereinstellungen.
„Auf diesem Desktop eine eigene Persona verwenden“ aktiviert ausdrücklich die
erhaltene lokale Persona. Ohne Kopplung gilt sie weiterhin lokal. Es gibt keinen
Profil-Bestandsupload oder eine zweite serverseitige Bearbeitungslogik. Ist die
Kontovorgabe nicht erreichbar, meldet Desktop den Standardstil; ein altes lokales
Profil wird nicht stillschweigend als Kontovorgabe ausgegeben.

## Historisch lokal installiert am 6. Oktober 2026

Laufzeitstand `a14b493`, aus unveränderlichem Git-Export gebaut:
`lumen-server-personas:a14b493` für API/Worker und
`lumen-server-web-personas:a14b493` für Web. Enthält auch die inzwischen
abgeschlossene Trennung von Nutzerdateien und Anwendungsdaten (`6b9f60a`).

- Gesamtsuite vor dieser Integration: 167 bestanden, 8 optionale übersprungen.
  Nach Integration: 20 Prüfungen für Personas, Engine, Dateizwecke und Projekte
  bestanden; zusätzliche 8 Prüfungen mit dem parallel bearbeiteten Werkzeugpfad
  bestanden. Persona-Stile wurden sowohl mit normalen als auch strukturierten
  Antworten geprüft. TypeScript/Vite und Ruff bestanden; der bestehende
  Vite-Hinweis zu großen Bundles bleibt.
- Browserprüfung bestanden: Vorlagen, Vorschau, Anpassungen, Konflikte und
  Fehlererhalt, Neuladen, Zurücksetzen, Gesprächsauswahl und Folgefragen,
  DE/EN, vier Bildschirmbreiten, keine JavaScript-Ausnahmen.
- Installierter HTTPS-Pfad: Katalog, Speichern/Lesen, Revisionskonflikt,
  Gesprächsauswahl, Wiederholung derselben Anfrage und Abbruch bestanden.
  Die installierte Engine verwendete das gespeicherte Profil einschließlich
  Gesprächsvorlage bei einer kontrollierten Modellantwort. Modellqualität
  wurde nicht bewertet; es war keine externe Modellanfrage erforderlich.
  Das synthetische Konto und seine Testdaten wurden danach gelöscht.
- Laufende Images und Backend-Dateien sowie HTML/JS/CSS über HTTPS stimmen
  mit dem geprüften Build überein; API gesund, Web und Worker laufen.

Nachweise in `.runtime/persona-{full,integrated,shared-integration,browser,live-check}.log`
und `.runtime/persona-image-hashes.json`. Vorherige Images und Datenbanksicherung:
`.runtime/persona-previous-images.json` und `.runtime/persona-before-rollout.dump`.
