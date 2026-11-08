"""Existing calendar presentation merge contracts through native HTTP."""
import pytest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import test_calendar_preferences as cases
from test_rust_api import rust_server as rust_server
from test_rust_api import auth
from test_auth import account
from test_rust_calendar_series import native_calendar as native_calendar
from test_rust_calendar_series import separate_database as separate_database


@pytest.mark.parametrize("scenario", [name for name in vars(cases) if name.startswith("test_")])
def test_existing_calendar_preferences(scenario, native_calendar):
    getattr(cases, scenario)()


def test_parallel_calendar_styles_preserve_both_edits_and_other_preferences(rust_server):
    owner, _ = account()
    original = owner.get("/api/inbox/preferences").json()
    owner.put("/api/inbox/preferences", json={**original, "notify_mail": True}).raise_for_status()
    ids = [str(uuid4()), str(uuid4())]
    path = "/api/inbox/preferences/calendar"

    def save(item):
        return rust_server.patch(path, headers=auth(owner), json={"colors": {item: "blue"}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        for result in pool.map(save, ids):
            assert result.status_code == 200, result.text
    current = rust_server.get(path, headers=auth(owner)).json()
    assert current["colors"] == {item: "blue" for item in ids}
    assert owner.get("/api/inbox/preferences").json()["notify_mail"] is True
    denied = rust_server.patch(path, headers=auth(owner), json={"event_styles": {ids[0]: {"labels": ["bad\nlabel"]}}})
    assert denied.status_code == 422
    assert rust_server.get(path, headers=auth(owner)).json() == current
