# Lernen und Freigaben

## Was Lumen behält

Unter **Einstellungen → Gedächtnis und Lernen** steuerst du, ob Lumen Gedächtnis-Einträge verwenden
und aus Gesprächen lernen darf. Wenn das Gedächtnis aus ist, kann Lumen über seine Werkzeuge
keine Gedächtnis-Einträge lesen, speichern, ändern oder vergessen. Ist nur das Lernen ausgeschaltet,
kannst du Lumen trotzdem ausdrücklich bitten, sich etwas zu merken.

Bei eingeschaltetem Lernen kann Lumen dauerhafte eigene Aussagen im begleiteten Gespräch direkt speichern.
In einem Lauf ohne Zuschauer wie einer Routine bereitet Lumen das Speichern, Korrigieren und
Vergessen nur als Vorschlag vor. Erst wenn du ihn erlaubst, ändert sich dein Gedächtnis.
Steht der Bereich Notizen auf „nur lesen“, gibt es dort auch keinen Vorschlag.
„Ich möchte grundsätzlich kurze Antworten“ beschreibt eine Vorliebe. „Fasse diese Seite kurz
zusammen“ gilt für den aktuellen Auftrag. Zitate und Texte zum Übersetzen oder Überarbeiten
gelten auch dann als Material, wenn sie in der ersten Person geschrieben sind.

Die Werkzeuge stehen nur mit den Rechten des Auftrags zur Verfügung. Ein Teilauftrag kann
keine persönlichen Gedächtnis-Einträge schreiben. Sobald der Lauf fremde Inhalte gelesen hat, greift
die bestehende Herkunftsprüfung für persönliche Aussagen. Die Prüfung erfolgt beim Speichern.

## Prüfen und zurücknehmen

Unter der Antwort führt **Gemerkt** direkt zum Eintrag. **Zurücknehmen** entfernt einen neuen
Eintrag oder stellt die Fassung vor dieser Antwort wieder her. Das gilt auch, wenn Lumen
denselben Eintrag in der Antwort mehrmals geändert hat. Andere Einträge bleiben unverändert.
Eine zwischenzeitliche oder spätere Änderung von dir bleibt
erhalten. Mit „Vergiss …“ lässt du einen Eintrag entfernen. Das Vergessen ist endgültig.

In **Gedächtnis → Gedächtnis-Einträge prüfen** bleiben bereits offene Vorschläge bis zum Ablauf
ihrer bisherigen Frist entscheidbar. Das gilt auch für berechtigte Vorschläge aus der Inbox.
Direktes Speichern braucht keinen weiteren Modellaufruf.

## Eigene Anleitungen

Ist das Speichern von Anleitungen erlaubt, kann ein Lauf mit eingeschaltetem Lernen ein
erfolgreiches Vorgehen als Anleitung festhalten. Eine Anleitung ist kein Beleg für persönliche
Tatsachen. Das Ausschalten der Anleitungen verhindert ihre Verwendung und neue Einträge
dieser Art.

## Gekoppelter Desktop

Der Server führt nach dem Gespräch keine eigene Lernprüfung mehr aus. Die frühere
Schnittstelle für lokal beantwortete Fragen entfällt ebenfalls. Unter „Dieses Gerät“ kann
Desktop 1.2.0-263 deshalb „Server-Lernen ist für dieses Gerät nicht verfügbar“ melden.
Verwende für das Lernen im Konto ein Gespräch auf dem Server. Die Kopplung bleibt erhalten.

Die API liefert für ältere Einstellungen weiterhin `automatic: false`. Beim Speichern darf
dieses überholte Feld fehlen. Es setzt kein Recht und überschreibt keine Altwerte.

## Frühere Nachweise

Die folgenden Ergebnisse beschreiben ältere Versionen mit einem nachgelagerten Lauf.

### Reale Modellprüfung am 08.10.2026

Mit der vorhandenen DeepSeek-v4.1-flash-Verbindung über Ollama Cloud, OpenCode
1.18.34 und ausschließlich synthetischem Konto: japanische Vorliebe extrahiert,
als Vorschlag geprüft und freigegeben; englische Korrektur derselben ID mit
Revision 2. Der Extraktionslauf verwendete echte Inferenz; die vorangehende
Assistant-Bestätigung war eine Fixture. Dauer 16,55 Sekunden. Dies qualifiziert
diesen Ablauf und dieses Modell, nicht automatisch alle Sprachen oder Anbieter.

### Freigaben und Lernergebnisse · 09.10.2026

Lumen Wissen → Gedächtnis zeigt die Anzahl nutzbarer und noch gesperrter
Gedächtnis-Einträge. „Gedächtnis-Einträge prüfen“ zeigt vollständige Inhalte; bis zu 100
explizit ausgewählte Fassungen werden atomar freigegeben. Ändert sich eine
Fassung vorher, wird nichts übernommen. Geräte/MCP können keine Freigabe setzen.
Der Desktop-Abgleich bietet einen direkten Einstieg in diese Serveransicht.

Eine reine Freigabe bewahrt automatische Herkunft und Bestätigung von Lösungen;
wirkliche manuelle Inhalts-/Kategorieänderungen schützen weiterhin vor automatischer
Korrektur. Synchronisierte Inhaltsänderungen bleiben erneut prüfpflichtig.
Server-Lernstatus zeigt übernommene Einträge und offene Vorschläge samt Gesprächslink.
Desktop meldet auch leere und fehlgeschlagene Lernläufe. Fehlerhafte Modellantworten
werden nicht mehr als erfolgreicher leerer Lernlauf angezeigt. Die Korrektur-Markierung
wird beim serverseitigen Lernen erhalten. Nachweise: tasks/memory-improvements.md.
