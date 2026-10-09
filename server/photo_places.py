"""Approximate locality names from a bundled GeoNames snapshot; no network access."""

from functools import cache
import gzip
import json
import logging
import math
from pathlib import Path

DATA = Path(__file__).with_name("photo-data") / "cities1000.json.gz"
RADIUS_KM = 25


@cache
def index():
    cells = {}
    try:
        with gzip.open(DATA, "rb") as source:
            raw = source.read(24 * 1024**2 + 1)
        if len(raw) > 24 * 1024**2:
            raise ValueError("Oversized place database")
        for identity, name, country, lat, lon in json.loads(raw):
            cells.setdefault((math.floor(lat), math.floor((lon + 180) % 360 - 180)), []).append((identity, name, country, lat, lon))
    except (OSError, ValueError, TypeError):
        logging.getLogger(__name__).warning("Local photo place database is unavailable")
        return {}
    return cells


def nearby(latitude, longitude):
    if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    latitude, longitude = float(latitude), (float(longitude) + 180) % 360 - 180
    angle = RADIUS_KM / 6371
    delta_lat = math.degrees(angle)
    # A polar cap spans every longitude; ordinary bounding boxes wrap at the date line.
    delta_lon = 180 if abs(latitude) + delta_lat >= 90 else math.degrees(math.asin(math.sin(angle) / math.cos(math.radians(latitude))))
    longitudes = {((cell + 180) % 360) - 180 for cell in range(math.floor(longitude - delta_lon), math.floor(longitude + delta_lon) + 1)}
    best, distance = None, RADIUS_KM
    cells = index()
    for lat_cell in range(max(-90, math.floor(latitude - delta_lat)), min(90, math.floor(latitude + delta_lat)) + 1):
        for lon_cell in longitudes:
            for identity, name, country, lat, lon in cells.get((lat_cell, lon_cell), ()):
                haversine = math.sin(math.radians(lat - latitude) / 2) ** 2 + math.cos(math.radians(latitude)) * math.cos(math.radians(lat)) * math.sin(math.radians(lon - longitude) / 2) ** 2
                km = 12742 * math.asin(math.sqrt(min(1, max(0, haversine))))
                if km < distance:
                    distance = km
                    best = {"id": identity, "name": name, "country": country, "distance_km": round(km, 1), "source": "GeoNames"}
    return best
