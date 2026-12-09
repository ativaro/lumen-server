# Meeting & Radio im Web

Ein gemeinsamer App-Einstieg mit zwei Tabs. Die Medienbibliothek zeigt die
berechtigten Inhalte des Kontos und verwendet bestehende Dateiversionen, Quoten
und RLS-Grenzen. Neue Aufnahmen sind persönlich; vorhandene Medien behalten ihre
Identität und Rechte. Es gibt keine globale Projektwahl.
Keine heimliche Mikrofonaufnahme oder automatische Übertragung an Anbieter.

1. Meeting: ausdrücklich gewählte Aufnahme hochladen/abspielen, vorhandenes
   Transkript bearbeiten und mit ausgewählten Quellen einen dauerhaften
   Zusammenfassungsauftrag erstellen. Original und Transkript getrennt referenzieren.
2. Radio: ausschließlich ausgewählte Notizen/Textdateien in ein Hörskript umsetzen,
   Quellen sichtbar halten, Ergebnis prüfen und Browser-Wiedergabe anbieten.
3. Transkription und Vertonung: eigener optionaler Server-Sprachdienst; die
   Medienbibliothek darf unkonfigurierte Dienste nicht als verfügbar ausgeben.
   Begrenzte Dateien, Abbruch/Queue, Besitzerrechte nach Wartezeiten und echte
   Sprachabnahme. Browseraufnahme und Sprachdialog bauen auf demselben Dienst auf.
4. MCP: mit den vorhandenen Aufgaben-/Artefaktfreigaben; Bibliothek unter Artefaktrecht lesen, Verarbeitung unter Aufgabenrecht starten. Keine frei wählbaren URLs, lokalen Pfade oder
   unbestätigte Aufnahme. Quellenfreigaben werden bei Ausführung erneut geprüft.

Im Gespräch startet `lumen_media_transcribe` einen dauerhaften Auftrag und liefert
dessen ID. `lumen_media_result` liest später Status und fertiges Transkript
mit der Medienfreigabe und den weiterhin gültigen Quellrechten. Laufende
Aufträge liefern keinen fertigen Text; lange Ergebnisse haben `next_offset`.
Zusammenfassung und Hörskript schreibt Lumen im Gespräch selbst; die Knöpfe im
Audio Studio legen dafür gewöhnliche Aufträge an (`docs/audio-desktop-boundary.md`).
Das LLM kann so das Ergebnis selbst verwenden, ohne erneute Transkription oder
manuelles Kopieren. Es wartet dafür nicht innerhalb derselben Modellrunde auf
einen nachgelagerten Auftrag. Private Ergebnisse bleiben privat.

Abnahme pro vollständigem Weg: synthetische Datei, Browser-Wiedergabe, überprüfbares
Transkript/Ergebnisartefakt, Wiederholung/Abbruch, Entzug und zweiter Nutzer,
DE/EN, Tastatur und Mobilansicht. Ein Upload ohne echte Transkription schließt
weder dieses App-Epic noch den Sprach-Punkt ab.

## Browseraufnahme

Mikrofon ausschließlich nach Klick und Browserberechtigung. Mono-PCM mit 16 kHz,
maximal 15 Minuten; AudioWorklet schreibt keinen Ton auf die Ausgabe. Pegel,
Aufnahmedauer, Stoppen und Verwerfen bleiben sichtbar. Wahlweise Ende nach drei
Sekunden Stille (Umgebungspegel einstellbar), nach zwölf Sekunden ohne Sprache.
Ohne Audiodaten beendet ein Watchdog die Aufnahme; schon erfasste Daten bleiben
bei einer Unterbrechung erhalten. Stoppen, Navigation und verspätete Berechtigung
geben Tracks frei. Die Aufnahme bleibt als Blob im Browser und wird erst durch
„Nur speichern“ oder „Speichern und zu Text machen“ in das persönliche Konto
übertragen. Navigation warnt vor Verlust; Radio-Wechsel während ungespeicherter
Aufnahme bleibt gesperrt.

Erkennung folgt als bewusster separater Auftrag: über „Speichern und zu Text machen“
oder später über „Zu Text machen“ an der Aufnahme. Der fertige Text wird mit der
Aufnahme gespeichert. Noch kein automatisches Senden
an das LLM, kein dauernd lauschender Dialog. `Permissions-Policy` erlaubt nur dem
eigenen Origin Mikrofonzugriff. Native Browserkontrollen dienen der Wiedergabe.

Referenzen: [AudioWorklet-Vertrag](https://developer.mozilla.org/en-US/docs/Web/API/AudioWorkletProcessor/process),
[Browserberechtigung](https://developer.mozilla.org/en-US/docs/Web/API/MediaDevices/getUserMedia),
[AudioContext-Ausgabe](https://developer.mozilla.org/en-US/docs/Web/API/AudioContext/AudioContext).

## Diktat im gemeinsamen Suchfeld

Der Mikrofonknopf öffnet eine kleine Aufnahmeansicht. „Diktat starten“ erlaubt
Übertragung an den eigenen Server nach Sprechende (3 Sekunden Stille; 12 Sekunden
ohne Stimme; höchstens 90 Sekunden). Umgebungspegel bleibt einstellbar. Das Ergebnis
wird an den vorhandenen Entwurf angehängt, niemals automatisch an das LLM gesendet.

`POST /api/speech/dictate` akzeptiert begrenztes Mono-PCM/WAV mit 16 kHz.
Es verwendet dieselbe Offline-Erkennung wie das Audio Studio. Diktate laufen je API
nacheinander in der Reihenfolge ihres Eingangs; ein Diktat wartet nicht auf eine
Aufnahme des Workers und wird nicht abgewiesen, weil eine andere Erkennung läuft.
Der Erkenner nutzt so viele Fäden, wie der Prozess Prozessoren nutzen darf
(Zuordnung und CPU-Quote des Behälters), höchstens vier.
Sitzung und Kontostatus werden während und nach der Erkennung erneut
geprüft. Das Audio liegt nur in einem privaten temporären Verzeichnis (Compose:
API-tmpfs); kein Dateien-, Aufgaben-, Gedächtnis- oder Ereigniseintrag entsteht.
Abbruch, Verbindungsverlust und Zeitlimit stoppen den Kindprozess und räumen auf.
Ein Container-Neustart entfernt auch nach hartem Prozessausfall verbliebene tmpfs-Daten.
Der inzwischen vorhandene [Sprachdialog mit Antwort-Wiedergabe](voice-contract.md#gespräch-im-suchfeld)
ist ein ausdrücklich gestarteter eigener Modus. Diktieren allein sendet weiterhin
keinen Auftrag an das LLM.

Lokale Radio-Vertonung: [Vertrag und Ressourcen](voice-contract.md).

Implizite Medienlisten in geteilten Gesprächen filtern private Kandidaten vor
dem Ergebnislimit. Die persönliche Bibliothek selbst bleibt kontoweit. Siehe
[Account-Vertrag und technische Übergänge](account-resources.md).
