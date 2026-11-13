# Sammlungen und Orte · 08.10.2026

Aktuell bietet Photos Alben, persönliche Favoriten, Papierkorb, Orte und die
unten beschriebenen Aufnahmeserien. Ortsnamen und Mehrfachauswahl sind inzwischen
vorhanden; siehe [Orte](orte.md), [Ordnung](ordnung.md) und
[Entdecken](entdecken.md). Die folgende erste Lieferbeschreibung und ihre offenen
Punkte beziehen sich auf **08.–09.10.2026**, nicht auf den heutigen Gesamtumfang.

## Historische erste Sammlungs-Lieferung

Nutzerfeedback: Lieferung A ist als Pictus-Ersatz unzureichend. Die vollständige Bibliotheksbedienung bleibt das Ziel; die erste Rasteransicht ist keine UI-Abnahme des Gesamtumfangs.

Umgesetzt im Arbeitszweig:
- Interne Navigation für alle Fotos, Sammlungen, persönliche Drive-Favoriten, Orte und Papierkorb.
- Alben erstellen, umbenennen, löschen; Foto hinzufügen/entfernen. Zuordnungen folgen der Dateifamilie. Löschen eines Albums verändert keine Originale. Leserechte und Revisionsschutz gelten auch bei Änderungen der Zuordnungen.
- Papierkorb und Wiederherstellen verwenden die vorhandenen Drive-Aktionen.
- Orte aus verarbeiteten GPS-Metadaten, Gruppen in 0,1-Grad-Zellen, paginierte Liste und lokale Natural-Earth-Karte mit Fotoauswahl. Kein externes Geocoding oder Kartendienst. Ortsnamen, Reiseverlauf und Jahresfilter sind noch offen.
- Bei größeren Beständen werden Fotos, Alben und Orte seitenweise geladen. Virtualisierung und Mehrfachauswahl bleiben offen.

Prüfung: 11 Foto-/Bibliothekstests; echter Browserpfad für Erstellen, Hinzufügen, Umbenennen, Löschen, Favorisieren, Papierkorb/Wiederherstellen sowie DE/EN bei 320/390/768/1440 Pixeln. Ein bestehender Worker-Tod-Test hatte ein Rennen beim Lesen von /proc; behoben, danach grün. Unabhängiger Quellreview PL-1 bis PL-3 behoben und nachgeprüft.

Weitere Nutzerentscheidung: Gesperrter Ordner mit Passkey + Wiederherstellungsschlüssel, ohne PIN-Zugang. Der [gesperrte Ordner](gesperrter-ordner.md) ist inzwischen ergänzt. Die Entscheidung zur lokalen Personenerkennung steht noch aus. Personen, Aufräumen, Import, vollständige Migration und die restlichen Pictus-Funktionen sind weiterhin offen.

## Aufnahmeserien (09.10.2026)

Unter Duplikate lassen sich „Identische Dateien“ und „Aufnahmeserien“ getrennt
vergleichen. Serien übernehmen die EXIF-Gruppenregel aus Pictus
`server/internal/quality/tidy.go` (`queryBurstCandidates`/`burstKey`, 9c532102):
gleiche Sekunde, Quellordner, Kamera und Abmessungen. Lumen bindet zusätzlich den
Speicher und Datenbesitzer ein. Ungültige Zeitangaben, alte Fassungen, Papierkorb
und geschützte Medien kommen nicht in die Gruppe. Gruppierung erfolgt vor dem
Seitenlimit; große Serien bleiben über Cursor vollständig erreichbar.

Das sind Hinweise auf Serien, keine visuelle Ähnlichkeitserkennung. Pictus'
Dateinamenheuristik, Schärfebewertung und automatische Behalten-Empfehlung sind
nicht übernommen. Vorschauen nebeneinander, Dateiversionen, Originaldownload und
die bestehende manuelle Mehrfachauswahl nutzen dieselben Lumen-Aktionen. Keine
vorausgewählte Löschung; Papierkorb lässt sich wiederherstellen.

Vier Organisationstests einschließlich abweichender Ordner/Kamera/Abmessungen,
Datum, fremdem Arbeitsraum und nachträglichem Versionswechsel bestanden. Web-Build
und echter Browservergleich zweier ausdrücklich synthetischer Serienfixtures
bestanden (`lumen-serien-test.jpg`). Unabhängiges Review nach Schutz gegen
Tabwechsel während Pagination: APPROVE. Keine neue Migration oder Modelle.

Installiert als 43affe8 (`lumen-server-photos-series` / `lumen-server-web-photos-series`),
API healthy, OCR und Bildmodelle weiterhin bereit. HTTPS-Serienbereich geprüft;
im bestehenden privaten Demobestand sind keine passenden Kameraserien vorhanden,
der Leerzustand benennt dies. Backup und Rückweg in `system.md`. Kein Push.
