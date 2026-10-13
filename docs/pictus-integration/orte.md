# Lokale Ortsnamen

Die bestehende GPS-Gruppierung bleibt erhalten. Ergänzt wird der nächstgelegene
Ort im Umkreis von höchstens 25 km aus GeoNames cities1000. Die Oberfläche zeigt
„Nähe …“, keinen behaupteten Aufnahmeort oder eine Adresse. Außerhalb dieses
Radius bleiben die Koordinaten sichtbar. Die Datenbank enthält 171174 Orte,
komprimiert 2.8 MiB. Laufzeit und Karte benötigen keine Netzverbindung.

Quelle: https://download.geonames.org/export/dump/cities1000.zip, abgerufen
09.10.2026, CC BY 4.0. Original-Hash und reproduzierbare Reduktion stehen in
`deploy/build_photo_places.py`; Original-README und Lizenz in
`licenses/geonames/`. Reduziertes gzip SHA256:
`c50676f9d90845606f4a81ab656c8a72b2efddb1a0fde167ca25a52a6bc4e66b`.
Aktualisierung erfolgt bewusst mit neuem geprüften Snapshot, nicht im Hintergrund.

Prüfung: vier Tests für echte Zürichdaten, leeren Ozean, Datumsgrenze, Polnähe,
fehlende Datenbank und bestehende arbeitsraumgebundene Fotoabfragen. Web-Build
und Browser unter 127.0.0.1:18790: Ortsname sichtbar, Auswahl filtert das richtige
Testfoto. Unabhängige lesende Prüfung APPROVE. Im kombinierten Image photos-variants:fafe0df installiert; echte Containerprobe Zürich erfolgreich.

Der Nutzer hat einen optionalen Online-Dienst gewünscht. Anbieter/Zugang ist
noch offen. Es erfolgt kein automatischer Versand an öffentliche Geocoder.
