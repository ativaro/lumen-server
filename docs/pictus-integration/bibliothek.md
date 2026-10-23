# Freigegebener Entwurf: Bibliothek

Der folgende Bericht beschreibt die freigegebene erste Bibliotheksgestaltung
vom **08.10.2026**. Seine damals fehlenden Personen-/Projektfunktionen und
Formatgrenzen sind kein heutiger Funktionskatalog. Aktuelle Bibliotheksidentitäten
und Formate: [Photos-Verzeichnis](photos-verzeichnis.md), [Formate](formate.md).
Pictus-Pfade in der Herkunftstabelle sind externe Originalquellen, keine fehlenden
Lumen-Dateien.


08.10.2026: Nutzer hat **Bibliothek** mit optionalen Bilddetails aus den drei
Entwürfen freigegeben. Ausgangspunkt dieser Lieferung ist Server `42beb20`.

## Tatsächliche Wiederverwendung

| Lumen | Herkunft Pictus `9c532102` | Anpassung |
|---|---|---|
| `web/src/photo-grid.tsx` | `web/src/components/VirtualGrid.tsx`, vollständiger Ausgangscode | Scrollcontainer-Offset, einspaltiges Nachladen, Begrenzung bei verkürzter Liste, Fokus-Rückkehr und Tastaturnavigation |
| `web/src/photo-lightbox.tsx` | Bedienkern aus `web/src/components/Lightbox.tsx` | Identitätsgebundene Vorschau, begrenztes Nachbar-Preloading, temporäre Drehung und achsengebundenes Pointer-Wischen; Lumen-Daten/URLs, native Dialoge und vorhandene Aktionen statt Pictus-Store, Rollen und API |

Das ist **keine vollständige Übernahme** der 879 Zeilen umfassenden Pictus-Lightbox.
Gesichtsboxen, Bewertungen, Teilen und der Pictus-Tresoranschluss sind hier nicht
portiert. Die bestehenden Lumen-Alben-, Favoriten-, Papierkorb-, Orts- und
Passkey-Funktionen werden weiterverwendet. Ihre Backendverträge ändern sich nicht.

## Verhalten

- Bildorientiertes Raster statt Dateikarten; kleine Vorschauen, Favoritmarkierung,
  Dateiname bei Auswahl/Hover/Fokus. Fehlende Vorschauen bleiben erkennbar.
- Klick öffnet die große Bildansicht. Pfeiltasten und Wischen wechseln Bilder;
  Escape schließt, der Fokus kehrt zur zugehörigen Kachel zurück. Kein automatischer
  Download des Originals bei einem Vorschaufehler.
- „Bilddetails“ im Raster aktiviert die seitliche Auswahlansicht. „Groß öffnen“
  wechselt von dort zur Lightbox. In der Lightbox sind Metadaten separat zuschaltbar.
- Album-, Favoriten-, Papierkorb-, Original- und Drive-Aktionen befinden sich beim
  ausgewählten Foto. Vorschauaufträge bleiben in den Bilddetails erreichbar.
- Alben sind zusätzlich direkt über die Fotobibliothek erreichbar. Das Raster lädt
  weitere Seiten nach und rendert nur das aktuelle Fenster; der manuelle
  Nachladebutton bleibt für Fehlerfälle und assistive Bedienung verfügbar.
- Personen/Motive und „An Projekt anheften“ werden nicht als funktionslose Knöpfe
  aus dem Entwurf übernommen. Personen benötigen die noch offene Modellentscheidung;
  Projektmaterial unterstützt derzeit Textkontext, noch keine Bildreferenzen.

## Nachweise

- `npm --prefix web run build`: TypeScript und Produktionsbuild grün.
- 17 PostgreSQL/API-Tests: `test_photos.py`, `test_photo_library.py`,
  `test_photo_locked.py`, `test_files_organization.py`, `test_file_versions.py`.
- `web/tests/photo-grid.html`, über Vite im echten Chromium: 10.000 **synthetische
  UI-Einträge**, weniger als 100 gerenderte Kacheln; Element 9876 fokussieren,
  Home/End/Pfeiltasten, verschachteltes Scrollen, einspaltiges Ende und Verkürzung
  auf zehn Einträge. Dies ist kein 10.000-Dateien-Importtest.
- `scripts/check_photos_browser.cjs`: echte lokale API, Drive-/Auftragsrückweg,
  Suche, Fokus, bytegleiches Original und DE/EN bei vier Bildschirmbreiten.
- `scripts/check_photo_collections_browser.cjs`: Alben anlegen, hinzufügen,
  umbenennen, löschen; Favorit, Papierkorb und Wiederherstellen gegen echte API.
- `scripts/check_photo_viewer_browser.cjs`: Vorschau, Pfeile, Wischen, Drehung,
  verschachtelter Dialog, Fokus, DE/EN 320–1440 px; simulierte HTTP-Fehler für
  Vorschau-Retry und sichtbare Mutationsfehler. Keine externen Bilder/Modelle.
- Der Browsertest entdeckte eine unterbrochene Wischgeste beim Metadatenrefresh.
  Der Pointer-Listener bleibt nun für dieselbe Foto-ID bestehen und verwendet
  den aktuellen Navigationscallback. Schnelles Blättern unmittelbar vor dem
  Wischen wird im wiederholbaren Test abgedeckt.

Die vollständige Pictus-Parität bleibt im bestehenden `todo.md` offen.

## Installiert am 08.10.2026

Quellstand `9907ac2` ist in den Hauptcheckout integriert. Ausschließlich der
Webcontainer wurde durch `lumen-server-web-photos:9907ac2` ersetzt. API und Worker
behalten ihre Container-IDs und das Image `lumen-server-memory:d894dd5`; API healthy,
Worker running. Keine Datenmigration in dieser Lieferung.

HTTPS liefert die geprüften Foto-Artefakte bytegleich zum lokalen Build:

- `photos-C776Chvn.js`: SHA-256 `709f71195f8e4cb30a6846eaed40a30edf65aa36fcb970111335a92b98e12ff9`
- `photos-D7RrkOJe.css`: SHA-256 `b91d84e5ee4eb81d12fb8f616154af8b974c35d07ceab13a2b6730aec8cf713e`

Die Browserprüfungen liefen gegen eine separate lokale Testdatenbank mit
synthetischen Fotos, zusätzlich mit den produktiven CSP-Regeln. Keine Anmeldung
am privaten Produktionskonto für diese Prüfung. Gedrehte Bilder wurden nach
abgeschlossener Animation innerhalb der Bildfläche geprüft.

Rückweg: `services.web.image` in der lokalen `compose.override.yaml` auf
`lumen-server-web-memory:d894dd5` setzen und nur `web` mit
`docker compose -p lumen-server --env-file .env -f compose.yaml -f compose.override.yaml up -d --no-deps --no-build web`
neu erstellen. Gesicherte Konfiguration/Containeridentitäten liegen unter
`lumen-server/.runtime/photos-library-backup-20261008-162316/`.

## Ergänzende Prüfung am 09.10.2026

Aktuelles Raster mit 10.000 synthetischen UI-Einträgen erneut im Browser geprüft:
Sprung auf 9876 rendert 45 Kacheln, End erreicht 9999 mit 30 Kacheln. Ein neuer
PostgreSQL/API-Test durchläuft alle 10.001 Dateieinträge über 101 Cursorseiten ohne
Lücke/Dopplung (2,74 s gesamter Test). Dies qualifiziert Katalog und Virtualisierung,
nicht einen Import oder eine Bildanalyse von 10.000 echten Dateien.

Echte Testbibliothek: Bild öffnen/schließen gibt den Fokus an dieselbe Kachel
zurück. Abmelden und Anmeldung mit einem zweiten leeren Konto zeigt null Fotos,
keine Kacheln/Vorschauen der vorherigen Sitzung. Kein persistenter Foto-Cache.
Die Rückkehr aus anderen Lumen-Apps startet derzeit die Fotoansicht neu; für
diesen weitergehenden Bedienkomfort ist noch keine Zustandserhaltung gebaut.


## Rückkehr aus anderen Apps (09.10.2026)

Die Navigation merkt im Arbeitsspeicher Bereich, Album/Orts-/Entdeckenfilter,
Suche, Bilddetails-Modus, geöffnetes Bild und Rasterposition. Beim Wechsel zu
Drive, Projekten oder Aufträgen wird die Fotoansicht weiterhin vollständig
abgebaut. Bei Rückkehr werden die bisher besuchten Seiten und das gewählte Foto
frisch über die autorisierten APIs geladen, bevor die Position zurückgesetzt
wird. Kein dauerhaft gespeicherter Fotocache, keine zusätzlichen Abhängigkeiten.

Konto-, Arbeitsraumwechsel und Abmeldung verwerfen diesen Rückkehrzustand.
Ein neuer direkter Fotoaufruf hat Vorrang. Formulare, Mehrfachauswahl und
entsperrte Ordnerschlüssel werden nicht wiederhergestellt. Bei weniger Fotos
wird die Scrollposition an die verbleibende Länge angepasst. Nach Browser-
Neuladen beginnt eine neue Ansicht. Sehr tief besuchte Bestände benötigen beim
Zurückkehren erneut mehrere Seitenabfragen; eine spätere Anker-API kann dies
verkürzen. Die paginierten Album-/Ortsübersichten werden zunächst frisch geladen.

Nachweise: Web-/TypeScript-Build; echter API-Browserpfad Suche → Bild → Drive →
Apps → Fotos mit identischem Bild und Suchtext. Wiederholbare Browserfixture
`web/tests/photo-navigation.html`: 180 synthetische Einträge über drei Seiten,
Rückkehr auf die gemerkte Position (4055 px), Katalogschrumpfung auf fünf Fotos,
403 ohne sichtbare Fotos, Ansichtserhalt/Favoriten, Kontowechsel zurück zur
Bibliothek und neuer Fotoaufruf statt alter Filteransicht. Die Fixture ist ein
Navigationstest mit kontrollierten Antworten, kein Backend-Rechtenachweis.

Installiert als `lumen-server-web-photos-navigation:567dae2`; API/Worker bleiben
auf `lumen-server-photos-similar:b4c0841`. Live-HTTPS-Klickpfad Demo-Album → Suche
Bergsee → Bild → Drive → Apps → Fotos bestätigt Album, Suchtext und Bild.
Manifestbackup unter `lumen-server/.runtime/photos-navigation-backup-20261009-160618/`.
Screenshot: `/home/user/Documents/work/lumen-fotos-demo-20261008/lumen-fotos-rueckkehr-live.jpg`.
Keine Migration, keine DB-Änderung, kein Push.
