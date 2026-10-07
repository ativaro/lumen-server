# Lokale Vertonung

Radio bietet eine ausdrücklich installierte CPU-Stimme. Ein fertiges Hörskript
wird über „Text übernehmen“ in den bearbeitbaren Quelltext kopiert; „Text vertonen“
startet einen dauerhaften Auftrag. Sprache bewusst wählen: Deutsch, Englisch,
Französisch, Italienisch, Spanisch, Portugiesisch, Russisch, Chinesisch, Japanisch,
Koreanisch. Keine wortbasierten Sprachregeln oder heimliche Cloud-TTS-Anbindung.
Die Audiofassung ist ein eigenes unveränderliches WAV-Artefakt im Arbeitsraum;
Wiedergabe startet durch den Nutzer, Download und Desktop-Übergabe bleiben erhalten.

## Grenzen und Voraussetzungen

- Administrativer Download: feste GGUF-Dateien, zusammen rund 1,5 GB, gestreamt,
  Längen-/SHA-256-Prüfung und atomisches Ersetzen. Keine frei wählbaren Modell-URLs.
- Modell: Qwen3-TTS-12Hz-1.7B-Base (Apache-2.0), ggml-org-Quantisierung;
  native llama.cpp b11433 (MIT) aus gepinntem Quellarchiv. Originalhinweise und
  Inventar liegen im Repository. Keine Qwen-Python-/Transformers-Abhängigkeiten.
- Mindestens 8 GB Host-RAM; Compose-Worker maximal 6 GB statt bisher 2 GB.
  Das Limit reserviert keinen Speicher. Die API bleibt bei 2 GB. Ein angepasster
  Worker unter 6 GB lehnt die Vertonung ab; sonstige Apps bleiben nutzbar.
- Maximal 18.000 Zeichen, 64 MB WAV und 30 Minuten Rechenzeit. Die native
  Vocoder-Speichernutzung verlangt kurze, begrenzte Unicode-Abschnitte. Übergänge
  können hörbar sein; kein Echtzeit-Streaming und keine wählbare Personenstimme.
- Die erste Version verwendet eine synthetische Grundstimme ohne Referenzaufnahme.
  Keine Sprachklon-Funktion. Sprache ist fest gewählt; Mischsprache ist möglich,
  aber nicht in gleicher Qualität wie bei einem Sprachwechsel pro Abschnitt.
  Ausgabe prüfen: generative Sprache kann Worte ungenau aussprechen oder verändern.

## Zugriff und Ausführung

`POST /api/media/speak` nutzt die bestehende idempotente Queue, Nutzer-/Bereichslimits,
frische Mitgliedschaft, Generation und Lease. `lumen_speak` benötigt die
Aufgabenfreigabe; der separate Abruf des Artefakts benötigt Artefaktrechte.
Keine implizite Notiz-/Gedächtnis-/Dienstquelle, kein LLM-Aufruf. Eingereichter Text
ist eine bewusste Kopie und bleibt wie andere Aufträge im Arbeitsraum erhalten.

Ein nativer Kindprozess sieht nur den eigenen Arbeitsordner, Systembibliotheken
und zwei lesbare Modell-Dateien. Landlock und seccomp sperren Netzwerk und andere
Benutzerdaten. Zeit-/Speicher-/Dateigrenzen gelten je Abschnitt; Abbruch und
Rechteentzug stoppen den Prozess. Elternausfall beendet ihn durch PDEATHSIG;
Queue-Recovery entfernt verbliebene temporäre Abschnitte. Erreichen der nativen
Frame-Grenze gilt als Fehler, nicht als vollständige Vertonung. Die WAV-Datei wird
erst mit dem erfolgreichen Auftragsabschluss gespeichert, niemals stückweise
als fertiges Ergebnis angezeigt.

Referenzen: [llama.cpp TTS](https://github.com/ggml-org/llama.cpp/blob/b11433/tools/tts/README.md),
[Qwen-Modellkarte](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base),
[gepinntes GGUF](https://huggingface.co/ggml-org/Qwen3-TTS-12Hz-1.7B-Base-GGUF/tree/ca27d74bc954b73dadab5b71ca265d87fc861a7c).

## Gespräch im Suchfeld

Der Mikrofonknopf bietet „Diktieren“ als Standard und „Gespräch“ als bewusste
Auswahl. Erst „Gespräch starten“ öffnet das Mikrofon. Die Erkennung läuft lokal;
der erkannte Text geht als normaler Gesprächsauftrag an den eingerichteten
KI-Anbieter. Ausgewählte Kontexte und der bisherige Gesprächszweig werden
übernommen. Textentwürfe bleiben erhalten. Antworten und ihre WAV-Fassungen
bleiben als normale Aufträge/Artefakte im Arbeitsraum, die Aufnahme selbst wird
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
