# Verschlüsselter Tresortransport und frühere native Clients

**Aktueller Bedienweg:** Lumen Vault öffnet im Browser und auf dem aktuellen
Desktop dieselbe gerätegebundene Server-App. Entschlüsselung und Bearbeitung
finden im vertrauenswürdigen Client statt; der Servertransport speichert
verschlüsselte KDBX-Fassungen mit Versionsprüfung. [Vault im Browser](vault-web.md)
beschreibt den heutigen Einstieg, [Mobile-Freigabe](vault-mobile-unlock.md) den
zusätzlichen iPhone-Weg. Gerätesicherungen haben einen [eigenen Menüpunkt](backups.md).

Der native Rust-/Qt-Tresor und seine unten beschriebenen Dialoge sind ein älterer
separater Entwicklungs-/Kompatibilitätsweg. Sie sind weder Voraussetzung noch
zusätzlicher Offline-Modus der aktuellen Desktop-App. Bestehende verschlüsselte
Tresore und Übernahmekopien bleiben erhalten; diese Dokumentation autorisiert
keine automatische Migration oder Löschung. Der Server erhält durch den
Versionsabgleich weiterhin keinen Hauptschlüssel.

## Historischer nativer Abgleichvertrag vom 06.10.2026

Ein persönlicher KDBX-Tresor pro Serverkonto, mehrere ausdrücklich berechtigte
Geräte. Die neue Fähigkeit `vault_sync` ist standardmäßig aus und unabhängig von
Restic-Sicherungen. Im nativen Vault werden verschlüsselte Fassungen bewusst
veröffentlicht oder übernommen. Keine automatische Aktivierung oder Übermittlung
persönlicher Daten bei Installation.

Server: ausschließlich KDBX-Chiffretext, SHA256, zufällige Versionskennung,
Vorgängerkennung und Zeitpunkt; kein Masterpasswort, keine Eintragsmetadaten und
keine entschlüsselnde Engine. Transaktionales Schreiben mit erwartetem Kopf und
idempotenter Uploadkennung. Bei einem Konflikt wird die konkurrierende Fassung
aufbewahrt, aber nicht zum aktuellen Stand gemacht. Benutzertrennung durch RLS
und frische Geräteberechtigung. Höchstens 64 MiB je Fassung, 200 Fassungen und
512 MiB pro Konto; kein automatisches Löschen früherer Versionen.

Desktop: Python transportiert nur bereits verschlüsselte Dateien. Der bestehende
native Rust-Broker prüft Hash, Formatgrenzen, KDBX-Authentifizierung und Schlüssel,
bevor eine Fassung lokal übernommen wird. Vorheriger lokaler Stand bleibt als
verschlüsselte Sicherung erhalten. Bei einem neuen Desktop erfolgt die
Entschlüsselung mit dem ursprünglichen Masterpasswort ausschließlich nativ.
Übernommene API/MCP-Freigaben werden deaktiviert und müssen lokal erneuert werden.
Ein Serveradmin kann den Dienst/Chiffretext löschen oder alte Fassungen anbieten;
er erhält dadurch keine Entschlüsselungsrechte. SHA256 allein beweist keine
Authentizität; die KDBX-Prüfung im Broker ist entscheidend. Ein erstmalig
wiederhergestelltes Gerät besitzt keinen unabhängigen Aktualitätsnachweis.

Die Oberfläche zeigt aktuellen Stand und frühere Fassungen, verlangt eine
konkrete Bestätigung beim Ersetzen und bewahrt Konfliktfassungen. In diesem
Schritt kann eine vollständige Fassung gewählt oder nativ **Einträge
zusammenführen** verwendet werden. Verschlüsselter Hintergrundtransport ist opt-in vorhanden; gemeinsame native Tresore
und Schlüsselrotation benötigen noch einen eigenen Schlüsselvertrag. Die bestehenden Prerelease-/Auditgrenzen des nativen
Tresors werden hierdurch nicht aufgehoben. Keine neuen Kryptobibliotheken.

Abnahme: zwei synthetische native Profile, Initialübernahme, konkurrierende
Veröffentlichung, verlorene Bestätigung, abgebrochener Upload, manipulierte Datei,
falscher Schlüssel, fremdes Konto, Widerruf, Versionswiederherstellung und keine
Klartextgeheimnisse in Transport/Logs/temporären Dateien.

## Bedienung

1. Desktop koppeln. Im Server unter **Geräte → Fähigkeiten verwalten** ausdrücklich
   **Verschlüsselten Tresor abgleichen** erlauben.
2. Im entsperrten nativen **Lumen Vault → Einstellungen → Serverabgleich…**
   Server/Konto prüfen. **Weitere Optionen → Lokale Fassung veröffentlichen** legt eine verschlüsselte
   Serverfassung an. Noch keine Übertragung durch das bloße Öffnen des Dialogs.
3. Auf einem neuen Desktop in der leeren Tresoransicht **Tresor von Lumen Server
   übernehmen…** wählen. Fassung auswählen und ursprüngliches Masterpasswort lokal
   eingeben. Bei vorhandenem Tresor zuerst lokal entsperren.
4. **Fassung übernehmen** prüft und ersetzt bewusst den gesamten aktiven Tresor.
   Verdrängte Dateien bleiben unter `sync-before-<SHA256>.kdbx` im privaten lokalen
   Tresorordner; heruntergeladene Fassungen unter `sync-incoming-<UUID>.kdbx`.
   Diese sind weiterhin verschlüsselt und benötigen das ursprüngliche Passwort.
   Frühere Fassungen können in ein leeres natives Profil importiert werden.
5. **Frühere Fassung entfernen…** löscht nur die konkret ausgewählte, nicht aktuelle
   Serverfassung nach Bestätigung. Lokale Kopien und Restic-Backups bleiben bestehen.

Keine stillen Wiederholungen nach Netzwerkfehlern: zuerst **Aktualisieren** und den
Serverstand prüfen. Unterbrochene Übernahmen verändern keine ungeprüften aktiven
Dateien; bei Fehlern nach atomarer Dateiersetzung gilt wie bisher ein unklarer
Commit und Vault wird gesperrt. Lokale Kopien werden nicht automatisch bereinigt.
Der bestehende Backup-Wizard schützt weiterhin aktive `vault.kdbx` und
`previous.kdbx`; die zusätzlichen Sync-Kopien sind keine garantierten Restic-Stände.

Geprüft mit `tests/test_vault_sync.py`, nativen Rust-/Qt-Prüfungen und
`scripts/check_vault_sync_live.py`. Der Live-Test benutzt zwei temporäre Profile,
installierten Broker/Transport und einen anschließend gelöschten Testnutzer.

Stand 06.10.2026: 9 Serverprüfungen einschließlich Rechte-/Pairing-Regressionen,
6 native Pythonprüfungen einschließlich Backup-Quellschutz, 25 Rustprüfungen
einschließlich Parser/Referenz-/Prozesstests und beide Qt-Prüfprogramme (27 Fälle)
bestanden. Clippy, Lizenzinventar und separater RustSec-Lauf grün; Abhängigkeiten
unverändert. Der Dialog wurde mit synthetischen Versionsdaten gerendert geprüft.
Der installierte Live-Test prüft ursprüngliche Übernahme, zwei Offlinefassungen,
Upload-Wiederholung, Konflikterhalt, Rückkehr zu einer früheren Fassung und Widerruf.

Migration 041 ist additiv. Rückbau nach Export/Erhalt benötigter Chiffretexte:
Router/Clients deaktivieren, dann `DROP TABLE vault_versions`. Bestehende Restic-
Repos und lokale Tresore sind unabhängig davon.

## Lokales Zusammenführen · 06.10.2026

**Vault → Einstellungen → Serverabgleich → Einträge zusammenführen** arbeitet
im bestehenden nativen Broker. Der Serververtrag bleibt unverändert: nur
verschlüsselte KDBX-Fassungen, keine Eintragsdaten. Neue IDs werden ergänzt;
unterschiedliche vorhandene IDs bleiben lokal und erhalten eine entfernte Kopie
mit `· Sync conflict` in der Eintragsliste; der Originaltitel bleibt gespeichert. Benutzerdefinierte Felder und Historie bleiben
enthalten. Wiederholung nach erneutem Entsperren erzeugt keine identischen Kopien.
Auslassungen löschen nichts; lokal gelöschte IDs werden als neue Konfliktkopien
wiedergefunden. API-/MCP-Verfügbarkeit wird vollständig deaktiviert.

Bewusst konservativ: keine Zeitstempelentscheidung oder automatische Auflösung
auch nur einseitiger Änderungen. Bestehende Ordner-/Datenbankmetadaten bleiben lokal.
Gleicher Tresorursprung ist erforderlich. Neue Gruppen inklusive Unterordnern,
leerer Gruppen, Reihenfolge und Metadaten werden ergänzt. Bereits vorhandene
Gruppen behalten ihre lokalen Eigenschaften/Positionen. Gelöschte lokale Gruppen,
kollidierende Gruppen-/Eintragskennungen, Anhänge/eigene Symbole und überschrittene
Profilgrenzen führen vor dem Schreiben zum Abbruch. Bestehende Dateien bleiben dabei unverändert. Benutzer
prüfen und bereinigen Konfliktkopien mit der vorhandenen Eintragsbearbeitung.
Das Ergebnis wird erst mit **Lokale Fassung veröffentlichen** übertragen.

Zusätzlicher Rust-Test: verschlüsselte Eintragsvereinigung, erhaltene Geheimnisse,
Verlauf, Wiederöffnung/Wiederholung, lokale Löschmarkierung und Strukturfehler.
Qt prüft die neue Aktion, Ausblendung im leeren Tresor und folgenloses Abbrechen.
Der Live-Test prüft zusätzlich Zusammenführen, erneutes Öffnen, Veröffentlichung
und Übernahme des Ergebnisses durch das zweite synthetische Gerät.

Qualifikation dieses Schritts: 26 Rust-Prüfungen (plus ein ausschließlich vom
Elterntest gestarteter Crash-Worker), 27 Qt-Prüffälle, Clippy mit Warnungen als
Fehler, vollständiges Lizenz-/Quellinventar und RustSec bestanden. Keine neuen
Abhängigkeiten; die kleine MIT-Engine-Ergänzung ist mit Herkunft/Hash dokumentiert.

## Neue Ordner übernehmen · 06.10.2026

Der native Abgleich ergänzt neue Ordner unter ihrem bestehenden oder zuvor
übernommenen Elternordner. Er erhält Metadaten und Reihenfolge, auch leere Ordner.
Bestehende lokale Ordner werden nicht verschoben/umbenannt. Lokal gelöschte
Ordner blockieren die gesamte Zusammenführung; zur Wiederherstellung muss bewusst
eine vollständige frühere Fassung gewählt werden. Es gibt keine stille Wiederbelebung.
Die KDBX-Hierarchie bleibt erhalten; die native Sammlungsansicht ist weiterhin
keine vollständige Ordnerbaum-Bearbeitung.

Vor dem atomaren Ersetzen authentifiziert und parst der Broker die exakt erzeugte
KDBX-Datei erneut. Damit werden auch kombinierte Format-/Tiefengrenzen geprüft,
die jede Eingabedatei einzeln noch einhalten kann. Das Serverprotokoll und seine
Berechtigungen ändern sich nicht; keine zusätzlichen Daten werden übertragen.

Prüfung: reale KDBX-Rundreise mit verschachtelten/leeren Gruppen und Metadaten,
Reihenfolge, erneutem Öffnen, Konfliktkopien, Wiederholung, lokalen Löschmarkierungen,
UUID-Kollisionen in beiden Richtungen und zu tiefer Vereinigung bei unverändertem
aktivem Tresor. Der installierte HTTPS-Test verwendet zusätzlich KeePassXC zum
Anlegen neuer Ordner auf einem synthetischen Gerät und prüft den Empfang in Lumen.

Abnahme dieses Schritts: 27 Rust-Prüfungen und beide Qt-Prüfprogramme mit insgesamt
27 Fällen bestanden; der Dialogtest wartet nun auf das abgeschlossene Einlesen
nach dem Entsperren. Clippy, Lizenz-/Quellinventar und RustSec grün. Keine neue
Abhängigkeit. Der installierte HTTPS-Test mit KeePassXC-Gruppen, Veröffentlichung,
Übernahme und Widerruf ist bestanden; sein Testkonto wurde entfernt.

## Hintergrundtransport · 06.10.2026

Im nativen Serverabgleich **Automatik aktivieren**, nachdem lokale und aktuelle
Serverfassung übereinstimmen. Danach prüft der bestehende Desktop-Verbindungsdienst
im regulären Durchlauf (30 Sekunden Pause zwischen Durchläufen). Vault muss weder
geöffnet noch entsperrt sein. Er benötigt nur die bereits gespeicherte verschlüsselte
KDBX-Datei und die persönliche, widerrufbare Geräteverbindung. Kein Hauptpasswort
wird gespeichert oder an diesen Dienst weitergegeben. Das Verhalten ist standardmäßig aus.

Lokale Änderungen werden mit erwartetem Serverstand übertragen. Vor dem Senden
wird eine private UUID-Quittung atomar gespeichert: verlorene Antworten führen
zuerst zur Abfrage dieser UUID, niemals zum blinden Wiederholen. Bleibt der Ausgang
unklar, pausiert die Veröffentlichung. Ein geändertes Konto, Gerätetoken oder
Tresorverzeichnis deaktiviert die Automatik vor einer neuen Übertragung.

Neue Serverfassungen werden auch im gesperrten Zustand mit SHA256 geprüft und als
private `sync-incoming-<UUID>.kdbx` abgelegt. Die aktive Datei bleibt erhalten;
Authentifizierung, Übernahme und Zusammenführen erfolgen weiterhin lokal im
Rust-Broker nach Entsperren. Bei parallelen Änderungen stoppt das Veröffentlichen,
während weitere Serverfassungen empfangen werden können. Nach bewusster Übernahme
bzw. Zusammenführen/Veröffentlichung kann der gemeinsame Stand erneut aktiviert werden.
**Automatik ausschalten** funktioniert auch ohne Serververbindung. Die Oberfläche
liest lediglich den Status; das Schließen des Fensters beendet den Dienst nicht.
Benutzerdefinierte CLI-Verbindungsprofile synchronisieren keinen persönlichen Standardtresor.

Prüfungen: private Dateirechte/Symlinks, Standard-aus ohne Netzwerk, einmaliges
Senden bei verlorener Antwort, unbekannter Upload, Kontowechsel, Empfang mehrerer
Serverstände und parallele lokale Änderungen. Der installierte HTTPS-Test prüft
zwei echte KDBX-Profile mit beendeten Brokern, Upload/Quittung, Empfang und unveränderte
aktive Dateien bei Konflikten. Keine neue Bibliothek oder Serverberechtigung;
Prerelease-/Auditgrenzen bleiben unverändert.

## Lokale Vorschau · 06.10.2026

**Änderungen prüfen** lädt die ausgewählte Fassung und lässt den entsperrten
lokalen Broker neue Einträge und Konfliktkopien zählen. Authentifizierung,
Format- und Hashprüfungen sind dieselben wie beim Zusammenführen. Die Vorschau
ändert keine Tresorbytes und entzieht keine bestehenden Freigaben. Titel und
Zugangsdaten bleiben auf dem Desktop. Der Dialog benennt übereinstimmende und
abweichende Fassungen; Veröffentlichen und Entfernen liegen unter **Weitere
Optionen**. Die vorhandenen Konfliktkopien bleiben separat bearbeitbar.

## Browser-Tresor (06.10.2026)

Lumen Server bietet jetzt zusätzlich eine persönliche Browseransicht auf genau
diese KDBX-Versionen und separate gemeinsame Tresore. Bearbeitung und automatisches
Zusammenführen erfolgen nur nach lokalem Entsperren; widersprüchliche Werte bleiben
als Konfliktkopien erhalten. Der gesperrte Desktop-Hintergrundtransport bleibt
unverändert. Gemeinsame Browser-Tresore sind noch kein gemeinsamer nativer Desktop-Tresor.
Passkeys und Geräte-PIN/Face ID: [Bedienung und Grenzen](vault-web.md).


Storage update 061: new vault ciphertext requires explicitly configured additional
storage; old database ciphertext remains readable until verified migration. Additional encryption of ordinary file objects is opt-in per storage target;
encrypted objects require the original server key. Recovery now requires the object
catalogue, original LUMEN_SECRET_KEY and all external targets; external targets are
not copied by the existing server recovery bundle. Do not roll back to pre-061
images after new encrypted writes or migration. See [storage](storage.md).
