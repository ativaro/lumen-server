import json
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_auth import account


@pytest.fixture(autouse=True)
def scripted_worker(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
from server import assistant_tools, weather, task_execution


PLACE = dict(
    id=2657896, name="Zürich", country="Schweiz", latitude=47.36667, longitude=8.55, timezone="Europe/Zurich"
)
WEATHER = dict(
    timezone="Europe/Zurich",
    current=dict(time="2026-10-06T23:00", temperature_2m=16.6, weather_code=3),
    current_units=dict(temperature_2m="°C"),
    daily=dict(time=["2026-10-06", "2026-10-07"], temperature_2m_max=[22.6, 24.8]),
    daily_units=dict(temperature_2m_max="°C"),
)
for field in weather.CURRENT.split(","):
    WEATHER["current"].setdefault(field, None)
    WEATHER["current_units"].setdefault(field, "unit")
for field in weather.DAILY.split(","):
    WEATHER["daily"].setdefault(field, [None, None])
    WEATHER["daily_units"].setdefault(field, "unit")


def transport(monkeypatch, handler):
    client = httpx.Client

    def make(**kwargs):
        assert kwargs == dict(timeout=10, follow_redirects=False, trust_env=False)
        return client(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(weather.httpx, "Client", make)


def test_place_search_preserves_ambiguity_and_bounded_query(monkeypatch):
    def handler(request):
        assert request.url.host == "geocoding-api.open-meteo.com"
        assert request.url.params["name"] == "http://127.0.0.1/private"
        assert request.url.params["count"] == "5"
        assert request.url.params["countryCode"] == "CH"
        return httpx.Response(200, json={"results": [PLACE, {**PLACE, "id": 1, "admin1": "Another region"}]})

    transport(monkeypatch, handler)
    result = weather.places("http://127.0.0.1/private", "CH")
    assert len(result["places"]) == 2  # No silent first-match location selection.
    with pytest.raises(HTTPException):
        weather.places("   ", "")
    for name, args in (
        ("lumen_weather_places", dict(query="Zürich", country_code="CH&url=localhost")),
        ("lumen_weather_forecast", dict(location_id=1, days=8)),
        ("lumen_weather_forecast", dict(location_id=-1)),
        ("lumen_weather_forecast", dict(location_id=1, url="https://localhost")),
    ):
        with pytest.raises(ValidationError):
            assistant_tools.TOOLS[name]["model"].model_validate(args)


@pytest.mark.parametrize("kind", ["redirect", "timeout", "large", "invalid", "error", "array"])
def test_provider_failures_do_not_leak_or_follow_redirects(monkeypatch, kind):
    requests = []

    def handler(request):
        requests.append(request)
        if kind == "timeout":
            raise httpx.ReadTimeout("private upstream detail", request=request)
        if kind == "redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/private"})
        if kind == "large":
            return httpx.Response(200, content=b" " * 128001)
        if kind == "invalid":
            return httpx.Response(200, text="private upstream detail")
        return httpx.Response(
            200, json={"error": True, "reason": "private upstream detail"} if kind == "error" else []
        )

    transport(monkeypatch, handler)
    with pytest.raises(HTTPException) as error:
        weather.places("Zürich", "CH")
    assert error.value.status_code == 502 and "private" not in error.value.detail
    assert len(requests) == 1


def test_forecast_rejects_unverified_place_and_incomplete_data(monkeypatch):
    data = {**PLACE, "id": 999}
    transport(monkeypatch, lambda request: httpx.Response(200, json=data))
    with pytest.raises(HTTPException):
        weather.forecast(PLACE["id"], 2)

    data = {**PLACE, "latitude": float("inf")}
    # Avoid non-standard Infinity encoding in httpx itself.
    monkeypatch.setattr(weather, "read", lambda *args: data)
    with pytest.raises(HTTPException):
        weather.forecast(PLACE["id"], 2)
    monkeypatch.setattr(
        weather, "read", lambda url, params: PLACE if url.endswith("get") else {"current": {}}
    )
    with pytest.raises(HTTPException):
        weather.forecast(PLACE["id"], 2)


def test_weather_unavailable_is_a_failed_receipt(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    task = client.post(
        "/api/tasks",
        json=dict(

            prompt="Wetter Zürich",
            idempotency_key=str(uuid4()),
        ),
    ).json()

    def unavailable(*args):
        raise HTTPException(502, "Wetterdienst nicht verfügbar.")

    monkeypatch.setattr(weather, "places", unavailable)
    calls = 0

    def respond(task, context, *args):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps(
                dict(action="tool", tool="lumen_weather_places", arguments=dict(query="Zürich"))
            )
        assert '"state": "failed"' in context and "Wetterdienst nicht verfügbar" in context
        return json.dumps(dict(action="answer", text="Aktuelle Wetterdaten sind derzeit nicht verfügbar."))

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(task["id"])
    receipts = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert len(receipts) == 1 and receipts[0]["state"] == "failed"
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "completed"


def test_worker_weather_receipts_and_source_reach_answer(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    task = client.post(
        "/api/tasks",
        json=dict(

            prompt="Wie ist das Wetter heute und morgen in Zürich?",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    queries = []

    def handler(request):
        queries.append(request)
        if request.url.path.endswith("search"):
            return httpx.Response(200, json={"results": [PLACE]})
        if request.url.path.endswith("get"):
            assert request.url.params["id"] == str(PLACE["id"])
            return httpx.Response(200, json=PLACE)
        assert request.url.host == "api.open-meteo.com"
        assert request.url.params["latitude"] == str(PLACE["latitude"])
        assert request.url.params["forecast_days"] == "2"
        assert request.url.params["timezone"] == "auto"
        return httpx.Response(200, json=WEATHER)

    transport(monkeypatch, handler)
    decisions = iter(
        [
            dict(
                action="tool", tool="lumen_weather_places", arguments=dict(query="Zürich", country_code="CH")
            ),
            dict(
                action="tool", tool="lumen_weather_forecast", arguments=dict(location_id=PLACE["id"], days=2)
            ),
            dict(action="answer", text="Zürich: 16,6 °C, Stand 23:00, Quelle Open-Meteo."),
        ]
    )
    contexts = []

    def respond(task, context, *args):
        contexts.append(context)
        return json.dumps(next(decisions))

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed", result
    calls = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert [c["name"] for c in calls] == ["lumen_weather_places", "lumen_weather_forecast"]
    assert all(c["state"] == "completed" for c in calls)
    assert len(queries) == 3
    assert all(
        s in contexts[-1]
        for s in ("16.6", "Europe/Zurich", "retrieved_at", "https://api.open-meteo.com/v1/forecast")
    )
