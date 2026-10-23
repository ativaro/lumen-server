# Notizabgleich und heutige Notes-App

**Aktueller Bedienweg:** Lumen Desktop öffnet Lumen Notes als Server-App mit
kontogebundener Sitzung. Notizen, Sammlungen und Editor werden direkt vom Server
bereitgestellt; ein zweiter nativer Notes-Editor oder Offline-Modus wird dadurch
nicht installiert. Siehe [Notes](wissen.md) und [Konto-/Projektmodell](account-resources.md).

Die hier dokumentierten Bridge-Endpunkte bleiben als Kompatibilität für bereits
vorhandene lokale Notizbücher und ältere Clients erhalten. Der frühere Dialog
„Jetzt abgleichen“ ist keine Anleitung für eine neue aktuelle Desktopinstallation.
Vorhandene lokale Daten, Checkpoints, Anhänge und Rechte dürfen bei einer Umstellung
nicht gelöscht oder automatisch neu zugeordnet werden. Die Übernahme historischer
lokaler Notizfassungen ist durch den aktuellen Server-App-Einstieg nicht zugesichert.

## Historischer nativer Client- und Abgleichvertrag (06.–07.10.2026)

Im Server zeigt [Lumen Notes](wissen.md) die abgeglichenen Ordner als Sammlungen.
KI-Freigaben sind davon getrennt: Synchronisieren allein erlaubt Lumen noch keinen
Zugriff als Auftragskontext. Die Serverfreigabe wird dort pro Notiz gesetzt;
lokale Desktop-Freigaben werden nicht automatisch übernommen.

Der Abgleich benötigt die Gerätefähigkeit `notes`, eine gültige Kontoverbindung
und ein zugeordnetes lokales Notizbuch. Neue Inhalte gehören zum Konto;
bestehende gemeinsame Ressourcen behalten ihre Rechte. Verknüpfte Anhänge
werden nur entsprechend ihrer gesonderten Freigabe übertragen. Gedächtnis und
Dateien außerhalb des Notizbuchs bleiben getrennt.

Vertrag: stabile UUID je Markdown-Notiz, lokale Checkpoints je Serveridentität und
Notizordner, bedingtes Schreiben gegen die zuletzt bestätigte Serverrevision.
Der Server liefert auch Löschmarker. Eine verlorene Bestätigung darf weder eine
zweite Notiz erzeugen noch die Revision bei identischem Inhalt erhöhen.

Bei beidseitiger Bearbeitung bleibt die lokale Fassung als sichtbare Konfliktnotiz
erhalten, anschließend wird die Serverfassung übernommen. Löschung gegen Änderung
bewahrt die geänderte Fassung. Lokale Schreib-/Löschoperationen verwenden die
bestehende Hashprüfung, Historie und atomare Dateiersetzung. Fehlende/nicht erreichbare
Ordner, unvollständige Scans und Rechteentzug führen zum Abbruch, nicht zur
Interpretation als gelöschte Notizen. Rechteentzug löscht keine lokalen Kopien.

Automatik: über den vorhandenen Desktop-Verbindungsdienst auch bei geschlossenem
Notes; bei geöffnetem Notes zusätzlich bei ruhendem Editor in regelmäßigen Abständen; manuelles Anstoßen im selben Dialog. Offline-Änderungen
werden beim nächsten erfolgreichen Durchlauf abgeglichen. Die konkrete Aktivierung verwaltet Lumen Notes für die jeweilige Verbindung;
Installation und Tests dürfen keine persönlichen Notizbücher als Testdaten verwenden. Sicherungen bleiben ein unabhängiger Schutz.

Abnahme mit synthetischen Notizordnern: zwei Geräte, Server-Webänderungen,
Offline-Änderungen, Bearbeitung gegen Bearbeitung/Löschung, verlorene Antwort,
Neustart, lokale Bearbeitung während Netzwerkanfrage, fremdes Konto, fehlende
Fähigkeit/Widerruf, Ordner-/Symlinkschutz und unveränderter lokaler Entwurf.

## Nutzung und Grenzen

1. Desktop wie bisher koppeln. Im Server unter **Geräte → Fähigkeiten verwalten**
   ausdrücklich **Notizen synchronisieren** zulassen.
2. In **Lumen Notes** die Serververbindung, das Konto und das zugeordnete
   persönliche Notizbuch prüfen.
3. **Jetzt abgleichen** oder den Hintergrundabgleich alle 60 Sekunden nutzen.
   Neue Desktopnotizen übernehmen den relativen Serverpfad; ältere Notizen ohne Pfad liegen in **Server**.
   Parallele lokale Fassungen erscheinen dort als **Konflikt · …**.

Ein lokaler Notizordner entspricht genau einem Serverbereich. Der Hintergrunddienst
verwendet den zuletzt ausdrücklich dafür aktivierten Notizordner; mehrere parallele
Hintergrund-Notizbücher sind noch nicht vorgesehen. Tags außerhalb des Markdown-
Textes und Echtzeit-Editing werden nicht repliziert. Ohne Anhang-Opt-in können
relative Bilder am zweiten Gerät fehlen; nachträgliches Aktivieren lädt kanonische
Anhänge nach. Keine E2EE: der Server speichert Text im zugriffsgeschützten Bereich.
TLS schützt die Übertragung. Das ist kein Tresor und ersetzt keine Sicherung.

Maximal 5000 Servernotizen einschließlich Löschmarkern; Titel bis 200 und Inhalte
bis 200.000 Zeichen. Bestehende lokale Scanlimits bleiben erhalten. Ein Durchlauf
läuft höchstens 60 Sekunden; bereits bestätigte Schritte bleiben gespeichert und
der nächste Durchlauf setzt anhand der Checkpoints fort. Nach erneuter ausdrücklicher Aktivierung im Serverabgleich arbeitet die Automatik
auch bei geschlossenem Wissen. Bestehende Aktivierungen werden nicht stillschweigend erweitert.
Der Verbindungsdienst muss laufen; ein separater Prozess hält lange Notizdurchläufe
von Geräte-Heartbeats fern. Ordneridentität und Kontobindung werden erneut geprüft. Wechsel der Kopplung oder des Notizordners braucht eine
erneute Aktivierung. Deaktivieren oder Rechteentzug löscht keine Kopien.

Verifikation: `tests/test_note_sync.py`, native `test_wissen_sync` und bestehende
`test_wissen`; `scripts/check_note_sync_live.py` nutzt zwei temporäre native
Notizbücher, die installierte CLI, zertifikatsgeprüftes HTTPS und ein wegwerfbares
Serverkonto. Es verwendet keine persönlichen Notizen und räumt sein Konto auf.


## Gemeinsame Bereiche, Ordner und Anhänge

Im Serverabgleich lässt sich neben dem privaten Bereich ein freigegebener
Team-Bereich wählen. Ein Bereichswechsel benötigt einen leeren lokalen Ordner;
Mitglieder und Schreibrechte werden bei jedem API-Aufruf geprüft. Rechteentzug
löscht keine lokale Kopie. Der Server speichert Notiztexte weiterhin im Klartext
innerhalb des zugriffsgeschützten Bereichs; dies ist keine Tresorfunktion.

Notizpfade werden mit ihren Revisionen übertragen. Neue Sammlungen werden sicher
angelegt. Verschiebungen verwenden einen dauerhaften lokalen Zwischenstand:
Zieldatei erstellen und prüfen, danach die unveränderte Quelle entfernen. Ein
Abbruch setzt diesen Ablauf fort; abweichende Dateien bleiben erhalten.

„Verknüpfte Bilder und Anhänge mitsynchronisieren“ ist separat ausgeschaltet.
Nach Aktivierung werden relative Markdown-Verweise auf reguläre Dateien im
Notizbuchordner `attachments` als unveränderliche Inhalte übertragen. Externe
URLs, andere lokale Ordner und Symlinks werden nicht mitkopiert. Maximal 16
Anhänge/64 MB pro Notiz, 16 MB pro Datei. Bestätigte Inhaltsprüfsummen verhindern
wiederholte Uploads. Angekommene Inhalte werden geprüft und überschreiben keine
veränderten lokalen Dateien. Ursprüngliche lokale Anhänge bleiben erhalten.

## Erweiterung für leere Sammlungen (7. Oktober 2026, Quellstand)

Neue Clients handeln `note_collections_v1` über `/bridge/me` aus. Leere Sammlungen
verwenden dieselbe Collection-Tabelle und die bestehende `notes`-Freigabe. Der
Abgleich vergleicht den vollständig gelesenen Namensstand vor dem Schreiben;
abweichende Serverstände werden erneut gelesen. Lokale Übernahme wird vorab
journalisiert. Nichtleere lokale Ordner werden bei einer entfernten Sammlung
behalten und als Konflikt gemeldet. Alte Server/Clients behalten den Notizabgleich.

Die Webansicht aktualisiert Notizen/Sammlungen im Hintergrund, ohne einen aktiven
Entwurf zu ersetzen. Sammlungen lassen sich dort umbenennen/verschieben, unter
Erhalt der Notiz-IDs, Inhalte und einer neuen Revision pro geänderter Notiz.

Prüfung: `tests/test_note_native_sync.py` verbindet zwei echte native Notebook-
Adapter mit ASGI und einer isolierten PostgreSQL-Datenbank. `LUMEN_DESKTOP_SOURCE`
kann das Desktop-Quellverzeichnis angeben; `LUMEN_NATIVE_SITE` optional die passenden
nativen Pythonpakete (Gio). Ohne native Abhängigkeiten wird diese Integration
sichtbar übersprungen. Serververträge stehen in `tests/test_note_sync.py`, lokale
Wiederaufnahme/Konflikte in `test_wissen_sync_folders.py` im Desktop-Repo.
