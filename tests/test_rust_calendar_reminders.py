"""The notification owner consumes native calendar state until its R19 takeover."""

import pytest

import test_calendar_reminders as cases
from test_rust_api import rust_server as rust_server
from test_rust_calendar_series import native_calendar as native_calendar
from test_rust_calendar_series import separate_database as separate_database


@pytest.mark.parametrize("scenario", [name for name in vars(cases) if name.startswith("test_")])
def test_native_calendar_state_preserves_reminder_delivery(scenario, native_calendar):
    getattr(cases, scenario)(None)
