"""Database round trips per request (debug builds report them in Server-Timing).

Every request pays its own round trips; on the cluster each costs about 0.7 ms because the
database runs on another node. These budgets keep the request path from growing again."""
import re

import pytest

from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")

# Round trips on the request path, including BEGIN and COMMIT. A browser session costs three:
# BEGIN with the role reset, the locked session lookup that also scopes the transaction, COMMIT.
BUDGETS = {
    "/api/me": 3,
    "/api/health": 4,
    "/api/tasks": 5,
    "/api/notifications": 5,
    "/api/vault/assistant/requests": 7,
    "/api/devices": 5,
    "/api/desktop-actions": 4,
    "/api/memory/learning-status": 3,
    "/api/conversations": 5,
    "/api/documents": 8,
    "/api/files": 3,
    "/api/project-collections": 3,
    "/api/code-library": 3,
    "/api/photos": 3,
    "/api/sync-preferences": 3,
}


def round_trips(response):
    match = re.search(r'sql;desc="(\d+)"', response.headers.get("server-timing", ""))
    assert match, "debug build without round-trip count: " + response.headers.get("server-timing", "")
    return int(match.group(1))


def test_read_routes_stay_within_their_round_trip_budget():
    client, _ = account()
    measured = {}
    for route in BUDGETS:
        client.get(route)
        response = client.get(route)
        assert response.status_code == 200, (route, response.status_code)
        measured[route] = round_trips(response)
    print("round trips:", measured)
    over = {route: (count, BUDGETS[route]) for route, count in measured.items() if count > BUDGETS[route]}
    assert not over, over
