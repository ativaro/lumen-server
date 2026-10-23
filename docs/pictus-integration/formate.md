# Lumen Photos: vollständiger Formatweg

Auftrag vom 23.10.2026: JPEG/PNG um GIF, BMP, TIFF, WebP, HEIC/HEIF,
AVIF, JPEG XL, DNG/CR2/CR3/NEF/ARW/RAF/ORF/RW2 sowie
MP4/MOV/M4V/WebM/AVI/MKV und Live Photos ergänzen.

Ausgang: installierte Quelle `794d9b4cb96c55d34cc0716943acd6945b3eb6a2`,
API/Worker `3e13bce9685998be42ec5a2dd9896c070291ecdffc2491b536fa8cb20c0e0ea0`.
Eigener Git-Worktree; bestehende Quellen und persönliche Geräte bleiben erhalten.

## Umsetzung und Abnahme

1. Gemeinsame Formatdefinition für Upload, Ordnerimport und Photos-Katalog.
   Reale Vorschau durch den vorhandenen begrenzten Offlineprozess; Originale
   über Größen-/SHA256-Vergleich unverändert. JPEG/PNG-Regressionen mitprüfen.
2. Zusätzliche Bilddecoder, fest gepinnt einschließlich Lizenzen. Synthetische
   Bilddateien und echte veröffentlichte RAW-Proben dekodieren. Orientierung,
   Transparenz, Farbprofile und beschädigte/falsch benannte Dateien prüfen.
3. Videoposter und autorisierte Wiedergabe einschließlich Byte-Bereichen und
   verständlichem Codec-Fallback. Bild und MOV im gleichen berechtigten Ordner
   als Live Photo verbinden, unabhängig von Importreihenfolge; Widerruf und
   Papierkorb dürfen keine fremde/alte Begleitdatei zeigen.
4. Oberfläche verwendet Panorama und bestehende Photos-/Drive-Bausteine.
   Tatsächlichen Browser mit synthetischem Konto, schmaler Ansicht und
   Tastatur prüfen; vor Abschluss Referenzabgleich.
5. Staging mit echten Dateien, danach scoped Übernahme des geprüften Standes
   gemäß bestehender Freigabe, Sicherung/Rückweg und installierten Hashes.

Animation/mehrseitige Bilddateien erhalten eine Standbildvorschau des ersten
bzw. primären Bildes. RAW-Vorschauen ersetzen keine verlustfreie Entwicklung.
Nicht jeder Kamera-/Videocodec ist durch die Dateiendung allein garantiert.
Keine neue globale Arbeitsraum-Auswahl; bestehende technische ACL-Zuordnungen
und Originaldateiversionen bleiben erhalten.

## Fortschritt

- [x] Bildformate durchgängig und geprüft
- [x] Video und Live Photos durchgängig und geprüft
- Browser-/Panorama-Prüfung mit gebauter Oberfläche erfolgt; tatsächliche
  Staging-Abnahme und Installation mit Sicherung/Rückweg werden im
  zugehörigen externen Standbeleg festgehalten.

## Geprüfte Grenzen

Zusätzliche Bildformate werden für die Anzeige in sRGB/SDR normalisiert. Bei
Animationen und mehrseitigen Dateien erscheint das erste/primäre Bild; das
unveränderte Original bleibt herunterladbar. Die gespeicherte Bildbearbeitung
bleibt auf JPEG/PNG begrenzt. Der Ende-zu-Ende-verschlüsselte Ordner behält seinen
bisherigen rein lokalen JPEG/PNG/WebP-Weg und sendet dafür keinen Klartext an
den Server.

Video erhält ein Poster und eine H.264/AAC-MP4-Wiedergabe bis 1920×1080;
begrenzter Offlineprozess, 128 MiB Ausgabe und höchstens 840 Sekunden
Transcoding. Container-Endungen garantieren nicht jeden enthaltenen Codec.
Live Photos verbinden JPEG/HEIC/HEIF mit gleichnamigem MOV im selben
berechtigten Ordner, unabhängig von der Importreihenfolge.

Vor der Auslieferung geprüft: 116 Photos- und 14 Drive-Freigabetests nach dem
Rebase, zusätzliche Graustufen-/Alpha-Regression, kompletter Ordnerimport mit
23 echten Dateien, acht reale CC0-Kamerafamilien, native Videowiedergabe im
Browser und isolierter Qt-WebEngine. UI in vier Themes und bei 320–1440 px;
Staging-Abnahme und Installation sind im externen Standbeleg nachzuweisen.
