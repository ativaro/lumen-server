import pytest

from server import calendar_provider_api as providers
from test_inbox_oauth import provider as provider


def test_provider_pagination_never_follows_another_host(monkeypatch):
    monkeypatch.setattr(
        providers,
        "request",
        lambda *args: (
            200,
            {},
            {"value": [], "@odata.nextLink": "https://attacker.example/v1.0/me/calendars?token=secret"},
        ),
    )
    with pytest.raises(ValueError, match="destination"):
        providers.collections({"provider": "microsoft"}, {})
