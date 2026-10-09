import gzip
import json
import math

from server import photo_places


def test_bundled_places_are_local_and_approximate():
    result = photo_places.nearby(47.3769, 8.5417)
    assert result["country"] == "CH" and "Zürich" in result["name"]
    assert result["distance_km"] < 2 and result["source"] == "GeoNames"
    assert photo_places.nearby(0, -140) is None
    assert photo_places.nearby(math.nan, 0) is None
    assert photo_places.nearby(91, 0) is None


def test_dateline_poles_and_missing_database(monkeypatch, tmp_path):
    path = tmp_path / "places.gz"
    rows = [[1, "Date line", "FJ", 0, -179.99], [2, "Pole", "", 89.999, 170], [3, "Edge", "", 30, 180]]
    path.write_bytes(gzip.compress(json.dumps(rows).encode()))
    monkeypatch.setattr(photo_places, "DATA", path)
    photo_places.index.cache_clear()
    try:
        assert photo_places.nearby(0, 179.99)["id"] == 1
        assert photo_places.nearby(89.999, -20)["id"] == 2
        assert photo_places.nearby(30, -180)["id"] == 3
        assert photo_places.nearby(0, 179) is None
        path.unlink()
        photo_places.index.cache_clear()
        assert photo_places.nearby(0, 179.99) is None
    finally:
        photo_places.index.cache_clear()
