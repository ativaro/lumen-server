# Große Quellen und Photos-Vorschauen

Dateigröße entscheidet nicht mehr, ob Drive eine unterstützte PDF-, Office- oder
UTF-8-Quelle für Lumen anbietet. MOV/andere Videos werden nicht als Textdokument
behandelt; die Meldung benennt den nicht unterstützten Typ unabhängig von der Größe.

`lumen_files_read` und `lumen_project_source_read` liefern höchstens 60.000 Zeichen
pro Aufruf, mit `next_offset`, `truncated`, Versionsnachweis und Zeichenbereich.
Weitere Abschnitte sind mit `offset=next_offset` erreichbar. Bei nicht angehängten
Drive-Dateien muss zusätzlich die zurückgegebene `revision` mitgegeben werden.
Eine geänderte Quelle erfordert einen Neustart bei Abschnitt null. Jeder Abschnitt
prüft erneut Zugriff, Gesprächsaudienz und Fassung. Ein Auszug darf nicht als
vollständige Zusammenfassung dargestellt werden. Große Quellen werden als Verweis
angehängt; ein unvollständiger Ausschnitt wird nicht still als vollständige Kopie
im Auftrag gespeichert. Die Kontextvorschau kennzeichnet den ersten Abschnitt.

Originale werden in 1-MiB-Puffern auf temporären Speicher kopiert und gegen Größe
und SHA-256 geprüft. Der gemeinsame Dokumentleser begrenzt parallele Verarbeitung;
Parser erhalten keine Anbieter-Zugangsdaten, höchstens 512 MiB Adressraum, fünf
CPU-Sekunden und acht Sekunden Laufzeit je Abschnitt. Office-Absätze/Zellen werden
beim XML-Lesen freigegeben; DTDs, XML-Entitäten, Makroausführung, externe Beziehungen
und Formelberechnung bleiben ausgeschlossen. Komplexe Quellen können das echte
Arbeitsbudget überschreiten; sie erhalten dann einen Fehler statt eines Serverabsturzes.

Photos erstellt für große Originale eine Arbeitskopie mit höchstens 8 MP. JPEG
nutzt reduzierte Dekodierung vor dem vollständigen Pixelaufbau; PNG wird im
abgeschirmten Prozess verkleinert. Der bestehende Go-Prozessor erzeugt weiterhin
320-/2048-Pixel-Vorschauen. Originalbytes, Auflösung, Orientierung und Metadaten
bleiben erhalten. Der frühere 40-MP-/64-MiB-Ausschluss für Vorschauen entfällt. Der Ordner-/NAS-Import verwendet denselben reservierten temporären Speicher und übernimmt auch größere Originale; Dateistempel werden vor und nach der Kopie geprüft.
Personen-/Motiverkennung verwendet dieselbe Vorbereitung. Vollauflösende und
modellgestützte Bearbeitung behält ihre getrennten tatsächlichen Arbeitsbudgets.

Dekodierung bleibt ohne Netz, mit zwei GiB Adressraum und 60 CPU-Sekunden begrenzt;
der Auftrag beendet hängende Kinder nach 90 Sekunden und bei Abbruch. Arbeitskopien
und temporäre Originale werden beim Verlassen des Auftrags entfernt. Kopieren
bewahrt eine freie Diskreserve, kontrolliert sie während der Übertragung und
veröffentlicht nur Inhalte derselben unveränderten freigegebenen Fassung.

Die Reduktionsmöglichkeiten entsprechen der [Pillow-Dokumentation für JPEG](https://pillow.readthedocs.io/en/stable/handbook/image-file-formats.html#jpeg)
und [thumbnail](https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.Image.thumbnail).
Es gibt keine neue Abhängigkeit; Pillow ist Bestandteil der vorhandenen lokalen
Photo-Laufzeit. Keine Datenbankmigration und keine automatische Änderung von Originalen.
