# Lumen: native Gedächtniswerkzeuge

Quellstand vom 08.10.2026. Opt-in-Qualifikation, keine Produktivinstallation.
**Der vollständige Ablauf ist mit `ollama/deepseek-v4.1-flash` geprüft;
der native Pfad bleibt standardmäßig aus.**

## Ablauf und Einbauorte

`server/worker.py` wählt bei `LUMEN_NATIVE_MEMORY_TOOLS=true` für normale
Assistant-Aufträge ohne Routinen oder Dienstreferenzen den nativen Pfad.
Ohne diese explizite Einstellung bleibt die bisherige Ausführung aktiv.
Die Einstellung ist für die Qualifikation gedacht; sie stellt noch nicht alle
App-Werkzeuge auf native Ausführung um.

`server/engine.py` startet ein privates Engine-Profil mit dem gewöhnlichen
`skill`-Werkzeug und einem MCP-Server. `server/skills/lumen-memory/SKILL.md`
beschreibt Lesen, Merken und Korrigieren. Die Engine führt die Modell-/Werkzeug-
Schritte selbst aus. Kein StructuredOutput-Entscheidungsprotokoll in diesem Pfad.

`server/native_tools.py` stellt mit dem installierten MCP-SDK vier bestehende
Werkzeuge bereit: Notizsuche, Notizlesen, bestätigte Erinnerungen durchsuchen und
Gedächtnisvorschau erstellen. Ein serverseitig erzeugter Zugang bindet die
Verbindung an genau Auftrag, Generation, Benutzer und Arbeitsraum. Diese Identität
ist kein Modellparameter. Die Sandbox erlaubt zusätzlich ausschließlich den
zugewiesenen Werkzeugport. Der Zugang und das temporäre Profil enden mit dem Lauf.

Der native Skill-Lader verwendet OpenCodes normalen Ripgrep-Unterprozess.
`server/sandbox.py` erlaubt dafür ausschließlich in diesem nativen Pfad lokale
Unix-Socketpaare als Prozess-Pipes. Voraussetzung ist Landlock ABI 9 oder neuer:
benannte Sockets außerhalb des Profils und abstrakte Sockets außerhalb seiner
Sandbox bleiben gesperrt, ebenso die normale Erzeugung von Unix-Sockets.
Auf älteren Kerneln startet der native Pfad nicht. Bestehende und Offline-Pfade
behalten ihre vollständige Socketpaar-Sperre und ABI-6-Mindestanforderung.

`server/assistant_tools.py` und `server/proposals.py` verwenden die vorhandenen
Fachrechte und Aufrufbelege. Korrekturen nehmen die bestehende Erinnerungs-ID samt
Revision an. Die Vorschau speichert den vorherigen Inhalt und seine Herkunft;
die Bestätigung aktualisiert genau diesen Eintrag und verweist auf den neuen
Quellauftrag. Doppelte Bestätigung, konkurrierende Änderung oder entzogene Freigabe
verhindern die Übernahme. Ein unklarer Schreibausgang stoppt den Lauf und seine
automatische Wiederholung.

`web/src/proposals.tsx` zeigt diese Änderung als „Erinnerung aktualisieren“ mit
vorherigem und vorgeschlagenem Inhalt. Nur „Genau so übernehmen“ speichert sie.
Ein neuer Lauf liest die bestätigte Fassung erneut über das Werkzeug.

## Kontext und Cache

Stabile Agentenanweisungen, Skillbeschreibung und Persona werden von wechselnden
Auftragsdaten getrennt. Erinnerungen werden im nativen Pfad über Werkzeuge geladen;
es werden nicht zusätzlich pauschal die letzten 30 Einträge vorangestellt.
Die Suche ist begrenzte Textsuche mit Seitennavigation, keine semantische Suche.

Engine und Provider übernehmen ihr normales Prompt-Caching. `tasks.engine_trace`
(Migration 068) speichert native Werkzeugzustände, geladene Skillnamen und die
gemeldeten Tokenwerte. Es speichert keine zusätzlichen Quelltexte oder Zugangsdaten.
Fehlende Nutzungsdaten sind unbekannt; Null ist kein belegter Treffer. Cache ersetzt
weder die Datenbank noch Kontextgrenzen. Wiederverwendung zwischen unabhängigen
Läufen ist providerabhängig und wird nicht aus Treffern innerhalb eines Laufs abgeleitet.

## Prüfung

- `tests/test_native_tools.py`: echter MCP-HTTP-Transport, falscher/abgelaufener
  Zugang, fremder Arbeitsraum, Widerruf, Generation, Rolle und Gerät, identischer
  Wiederholungsaufruf, konkurrierende Vorschauen, unklarer Schreibausgang und
  Aufräumen nach fehlgeschlagenem Engine-Start.
- `tests/test_sandbox.py`: echte Kernelprüfung des einzelnen Werkzeugports;
  andere Aufgaben-/API-/Datenbankports bleiben gesperrt. Verbundene Unix-Datagramm-
  Socketpaare können weder vor noch nach `fork` fremde benannte oder abstrakte
  Sockets über `connect`, `sendto` oder `sendmsg` erreichen.
- `tests/test_native_tools_live.py`: explizite isolierte Modellqualifikation,
  mit normalen Nutzerprompts ohne Skillnamen, echter Vorschauübernahme und frischem Lauf.
  Benötigt die `LUMEN_LIVE_MODEL_*`- und `LUMEN_LIVE_ENGINE_BIN`-Testparameter.
  `LUMEN_LIVE_PROVIDER_CONFIG` kann die ausdrücklich freigegebene bestehende
  Anbieterkonfiguration ausschließlich für den synthetischen Testprozess übergeben.
  Optional wählt `LUMEN_LIVE_NATIVE_MODEL=opencode/<Modell>` explizit ein
  OpenCode-Modell für die synthetische Prüfung; es gibt keinen automatischen Fallback.
- Browser: deutsche/englische Vorschau, Aufklappen des bisherigen Inhalts,
  Übernahme und Rücklesen derselben ID mit Revision 2 und geändertem Inhalt.

Mit OpenCode 1.18.34 und der vorhandenen Ollama-Cloud-Verbindung
`ollama/deepseek-v4.1-flash` bestand der Live-Test in 15,47 Sekunden auf Landlock
ABI 10. Beide Läufe luden den Skill erfolgreich über das native Werkzeug.
Der erste Lauf las die bestätigte Reisepräferenz und erstellte die Korrektur
„Bus → Zug“ für genau ihre bestehende ID. Bis zur Vorschauübernahme blieb die
Erinnerung unverändert. Ein neuer Engine-Prozess und eine neue Sitzung lasen
anschließend „Zug“; es blieb genau eine Erinnerung. Zugang und private
Engine-Profile wurden am Laufende entfernt. Ausschließlich synthetische Daten
wurden verwendet; die produktive Anbieterkonfiguration wurde nur gelesen.

Die Engine meldete im Korrekturlauf 1.536 und 2.048 gelesene Cache-Token, im
Abruflauf 1.398 und 1.974. Der erste Modellschritt beider Läufe meldete jeweils
null Cache-Token. Belegt ist damit Cache-Nutzung innerhalb der Läufe, keine
Wiederverwendung zwischen unabhängigen Läufen.

Dieser Nachweis gilt für den geprüften Ablauf und diese Modellkonfiguration.
Das lokale `Qwen3 4B Instruct Awq` übersprang den Skill auch bei ausdrücklicher
Aufforderung und bleibt unqualifiziert. Die zusätzlich geprüften kostenlosen
OpenCode-Modelle verweigerten den Zugriff mit HTTP 403. Es gibt keinen
automatischen Modellwechsel und keine Modellfähigkeiten simulierende Sonderlösung.

233 Regressionstests bestanden, 15 opt-in Fälle übersprungen; der echte
DeepSeek-Test wurde separat ausgeführt und bestand ebenfalls. Build, Ruff und
die Browserprüfung bestanden. Das unabhängige Code-Review gab den opt-in Quellstand
einschließlich der nativen Prozess-Pipes nach behobenen Findings frei; eine
Produktivinstallation ist damit nicht erfolgt. Lokale Belege:
`.runtime/native-memory-tests-final.log`, `.runtime/native-memory-deepseek-live.log`,
`.runtime/native-memory-ipc.log`,
`.runtime/native-memory-browser.log`, `.runtime/native-memory-preview-de.png`
und `.runtime/native-memory-applied-en.png`.

## Verwendete native Schnittstellen

- [OpenCode Agent Skills](https://opencode.ai/docs/skills/)
- [OpenCode MCP-Server](https://opencode.ai/docs/mcp-servers/)
- [OpenCode Server-API](https://opencode.ai/docs/server/)
- [Skill-Werkzeug der gepinnten Version 1.18.34](https://github.com/anomalyco/opencode/blob/v1.18.34/packages/opencode/src/tool/skill.ts)
- [Landlock: Netzwerk- und Unix-Socket-Isolation](https://docs.kernel.org/userspace-api/landlock.html)

Kein Modelltraining, keine selbstgeschriebenen Skills durch das Modell, kein
eigener KV-Cache und keine automatische Ausweitung auf andere Apps oder Rechte.
