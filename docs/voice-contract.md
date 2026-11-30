# Lokale Vertonung

Radio bietet eine ausdrücklich installierte CPU-Stimme. Ein fertiges Hörskript
wird über „Text übernehmen“ in den bearbeitbaren Quelltext kopiert; „Text vertonen“
startet einen dauerhaften Auftrag. Sprache bewusst wählen: Deutsch, Englisch,
Französisch, Italienisch, Spanisch, Portugiesisch, Russisch, Chinesisch, Japanisch,
Koreanisch. Keine wortbasierten Sprachregeln oder heimliche Cloud-TTS-Anbindung.
Die Audiofassung ist ein eigenes unveränderliches WAV-Artefakt des berechtigten Auftrags;
Wiedergabe startet durch den Nutzer, Download und Desktop-Übergabe bleiben erhalten.

## Grenzen und Voraussetzungen

- Administrativer Download: feste GGUF-Dateien, zusammen rund 1,5 GB, gestreamt,
  Längen-/SHA-256-Prüfung und atomisches Ersetzen. Keine frei wählbaren Modell-URLs.
- Modell: Qwen3-TTS-12Hz-1.7B-Base (Apache-2.0), ggml-org-Quantisierung;
  native llama.cpp b11433 (MIT) aus gepinntem Quellarchiv. Originalhinweise und
  Inventar liegen im Repository. Keine Qwen-Python-/Transformers-Abhängigkeiten.
- Mindestens 8 GiB Host-RAM; der ausführende Worker benötigt ein Speicherlimit
  von mindestens 6 GiB oder kein kleineres hartes Limit. Der aktuelle Compose-
  Standard beträgt 2 GiB für den Worker und 1 GiB für die API; für Vertonung muss
  `LUMEN_WORKER_MEMORY` ausdrücklich angepasst werden. Ein Limit reserviert
  keinen Arbeitsspeicher. Ohne passende Ausstattung wird die Vertonung abgewiesen;
  sonstige Apps bleiben nutzbar.
- Maximal 18.000 Zeichen, 64 MB WAV und 30 Minuten Rechenzeit. Die native
  Vocoder-Speichernutzung verlangt kurze, begrenzte Unicode-Abschnitte: ganze Sätze
  bis 100 Zeichen, der erste Satz allein, längere Sätze umbrochen. Datum, Uhrzeit,
  Zahl und gängige Abkürzung beenden keinen Satz. Übergänge können hörbar sein; kein
  Echtzeit-Streaming und keine wählbare Personenstimme.
- Die erste Version verwendet eine synthetische Grundstimme ohne Referenzaufnahme.
  Keine Sprachklon-Funktion. Sprache ist fest gewählt; Mischsprache ist möglich,
  aber nicht in gleicher Qualität wie bei einem Sprachwechsel pro Abschnitt.
  Ausgabe prüfen: generative Sprache kann Worte ungenau aussprechen oder verändern.

## Zugriff und Ausführung

`POST /api/media/speak` nutzt die bestehende idempotente Queue, Nutzer-/Bereichslimits,
frische Mitgliedschaft, Generation und Lease. `lumen_speak` benötigt die
Aufgabenfreigabe; der separate Abruf des Artefakts benötigt Artefaktrechte.
Keine implizite Notiz-/Gedächtnis-/Dienstquelle, kein LLM-Aufruf. Eingereichter Text
ist eine bewusste Kopie und bleibt beim berechtigten Auftrag erhalten.

Ein nativer Kindprozess sieht nur den eigenen Arbeitsordner, Systembibliotheken
und zwei lesbare Modell-Dateien. Landlock und seccomp sperren Netzwerk und andere
Benutzerdaten. Zeit-/Speicher-/Dateigrenzen gelten je Abschnitt; Abbruch und
Rechteentzug stoppen den Prozess. Elternausfall beendet ihn durch PDEATHSIG;
Queue-Recovery entfernt verbliebene temporäre Abschnitte. Erreichen der nativen
Frame-Grenze gilt als Fehler, nicht als vollständige Vertonung. Die WAV-Datei wird
erst mit dem erfolgreichen Auftragsabschluss gespeichert, niemals stückweise
als fertiges Ergebnis angezeigt.

Solange ein Auftrag „Text vertonen“ läuft, sind seine fertigen Abschnitte hörbar:
`GET /api/tasks/{id}/speech` nennt `total` und `ready`, `GET /api/tasks/{id}/speech/{n}`
liefert Abschnitt n (ab 1) als WAV. Beides nur für, wer den Auftrag lesen darf. Die
Abschnitte liegen im Arbeitsordner des Laufs und verschwinden mit ihm, auch bei Abbruch;
vor und nach dem Lauf ist nichts bereit.

Referenzen: [llama.cpp TTS](https://github.com/ggml-org/llama.cpp/blob/b11433/tools/tts/README.md),
[Qwen-Modellkarte](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base),
[gepinntes GGUF](https://huggingface.co/ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/tree/ca27d74bc954b73dadab5b71ca265d87fc861a7c).

## Vorlesen unter Heute

Unter Heute → Mein Tag hat der Morgen- und der Abendüberblick „Vorlesen“. Erst der Klick
fragt `GET /api/voice/status` und schickt den angezeigten Text an `POST /api/media/speak`
(Sprache der Oberfläche). Jeder Abschnitt spielt, sobald er berechnet ist, in der
Reihenfolge des Textes; der Block nennt den Abschnitt („Lumen berechnet Abschnitt 2 von
9 …“, „Lumen liest Abschnitt 2 von 9 vor“) und sagt vor dem ersten Ton, dass das dauern
kann. Die Stimme rechnet langsamer, als sie spricht: zwischen den Abschnitten entstehen
Pausen. Ist der Auftrag fertig, übernimmt die WAV-Fassung an derselben Stelle im Player
des Browsers mit seinen Bedienelementen. „Abbrechen“ bricht den Auftrag ab. Nach
15 Minuten ohne Fortschritt verweist der Block auf Aufträge. Ohne installierte Stimme
sagt der Block, wo die Serververwaltung sie einrichtet. Nichts spielt von selbst ab,
auch kein neuer Überblick.

## Gespräch im Suchfeld

Der Mikrofonknopf bietet „Diktieren“ als Standard und „Gespräch“ als bewusste
Auswahl. Erst „Gespräch starten“ öffnet das Mikrofon. Die Erkennung läuft lokal;
der erkannte Text geht als normaler Gesprächsauftrag an den eingerichteten
KI-Anbieter. Ausgewählte Kontexte und der bisherige Gesprächszweig werden
übernommen. Textentwürfe bleiben erhalten. Antworten und ihre WAV-Fassungen
bleiben als normale Aufträge/Artefakte des Kontos, die Aufnahme selbst wird
wie beim Diktat gelöscht. Die Auswahl der gesprochenen Sprache steuert TTS;
die Erkennung erkennt die Eingabesprache automatisch.

Nach drei Sekunden Stille geht der erkannte Text an Lumen. Während Antwort und
Vertonung ist das Mikrofon geschlossen. Nach der Wiedergabe hört Lumen erneut
zu. „Antwort unterbrechen“ startet den nächsten Hörabschnitt; „Gespräch beenden“,
Escape, Navigation und ein ausgeblendeter Browser-Tab beenden die Schleife.
Leise/Normal/Laut passt die Sprechschwelle an; zwölf Sekunden ohne Sprache beenden
den Abschnitt. Dies ist Pegelerkennung, keine perfekte semantische Sprecherkennung.
Falls der Browser Autoplay verhindert, erscheint „Antwort abspielen“.

Freigaben und Fehler beenden den automatischen Ablauf mit einem Hinweis auf
Aufträge. Ein laufender bekannter Auftrag wird bei Beenden abgebrochen; eine noch
nicht bestätigte Anlage wird nach Empfang ihrer ID abgebrochen. Bei verlorener
Verbindung während der Anlage ist das Ergebnis ungewiss und wird ausdrücklich
gemeldet. CPU-Erkennung, Modellantwort und Vertonung erfolgen nacheinander;
Antwortlatenz hängt vom Server und Anbieter ab. Kein Echtzeit-Streaming.
