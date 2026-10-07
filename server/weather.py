"""Bounded public weather reads; no user-controlled URL or ambient credentials."""

import json
import math
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException

GEOCODING = "https://geocoding-api.open-meteo.com/v1/"
FORECAST = "https://api.open-meteo.com/v1/forecast"
CURRENT = "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m"
DAILY = "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max"
PLACE_FIELDS = ("id", "name", "country", "country_code", "admin1", "latitude", "longitude", "timezone")


def read(url, params):
    try:
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            with client.stream("GET", url, params=params) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 128_000:
                        raise ValueError("response limit")
        data = json.loads(body)
        if not isinstance(data, dict) or data.get("error"):
            raise ValueError("invalid response")
        return data
    except (httpx.HTTPError, ValueError):
        raise HTTPException(
            502, "Der Wetterdienst ist derzeit nicht verfügbar. Keine aktuellen Wetterdaten erhalten."
        ) from None


def places(query, country_code):
    params = dict(name=query.strip(), count=5, language="de")
    if not params["name"]:
        raise HTTPException(400, "Bitte einen Ort angeben.")
    if country_code:
        params["countryCode"] = country_code
    data = read(GEOCODING + "search", params)
    rows = data.get("results", [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise HTTPException(502, "Die Ortssuche lieferte keine gültige Antwort.")
    return dict(
        places=[{key: row[key] for key in PLACE_FIELDS if key in row} for row in rows[:5]],
        source="https://open-meteo.com/en/docs/geocoding-api",
        attribution="Open-Meteo / GeoNames",
    )


def forecast(location_id, days):
    place = read(GEOCODING + "get", dict(id=location_id, language="de"))
    lat, lon = place.get("latitude"), place.get("longitude")
    if (
        place.get("id") != location_id
        or not place.get("name")
        or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in (lat, lon)
        )
        or not -90 <= lat <= 90
        or not -180 <= lon <= 180
    ):
        raise HTTPException(
            502, "Der Wetterort konnte nicht eindeutig bestätigt werden. Bitte die Ortssuche verwenden."
        )
    params = dict(
        latitude=lat, longitude=lon, current=CURRENT, daily=DAILY, forecast_days=days, timezone="auto"
    )
    data = read(FORECAST, params)
    if (
        not all(
            isinstance(data.get(key), dict) for key in ("current", "current_units", "daily", "daily_units")
        )
        or not data["current"].get("time")
        or not isinstance(data["daily"].get("time"), list)
        or len(data["daily"]["time"]) != days
        or not data.get("timezone")
        or any(key not in data["current"] or key not in data["current_units"] for key in CURRENT.split(","))
        or any(
            not isinstance(data["daily"].get(key), list)
            or len(data["daily"][key]) != days
            or key not in data["daily_units"]
            for key in DAILY.split(",")
        )
    ):
        raise HTTPException(
            502, "Der Wetterdienst lieferte unvollständige Daten. Keine verlässliche Vorhersage verfügbar."
        )
    return dict(
        location={key: place[key] for key in PLACE_FIELDS if key in place},
        retrieved_at=datetime.now(timezone.utc).isoformat(),
        timezone=data["timezone"],
        current=data["current"],
        current_units=data["current_units"],
        daily=data["daily"],
        daily_units=data["daily_units"],
        source=str(httpx.URL(FORECAST, params=params)),
        attribution="Weather data by Open-Meteo (https://open-meteo.com/), CC BY 4.0",
        data_kind="Weather model data, not a weather station measurement. Null values are unavailable, not zero. Weather codes follow WMO.",
    )
