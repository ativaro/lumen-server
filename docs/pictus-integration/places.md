# Local place names

The existing GPS grouping is kept. Added is the nearest
place within at most 25 km from GeoNames cities1000. The interface shows
“Near …”, not a claimed capture location or an address. Outside this
radius the coordinates stay visible. The database contains 171174 places,
compressed 2.8 MiB. Runtime and map need no network connection.

Source: https://download.geonames.org/export/dump/cities1000.zip, retrieved on
2026-10-09, CC BY 4.0. The original hash and reproducible reduction are in
`deploy/build_photo_places.py`; the original README and license in
`licenses/geonames/`. Reduced gzip SHA256:
`c50676f9d90845606f4a81ab656c8a72b2efddb1a0fde167ca25a52a6bc4e66b`.
Updating happens deliberately with a new checked snapshot, not in the background.

Verification: four tests for real Zurich data, empty ocean, date line, near the poles,
missing database and existing resource-bound photo queries. Web build
and browser at 127.0.0.1:18790: place name visible, selection filters the correct
test photo. Independent read-only review APPROVE. Installed in the combined image photos-variants:fafe0df; real container probe Zurich successful.

The user has asked for an optional online service. Provider and access are
still open. Nothing is sent automatically to public geocoders.
