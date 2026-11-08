"""The shared declaration preserves callable schemas and covers every registered builtin."""

import inspect

from server import assistant_tools
from server.devices import CAPABILITIES


def test_shared_tool_contract_matches_actual_call_signatures():
    assert set(assistant_tools.TOOLS) == set(assistant_tools.TOOL_CONTRACTS)
    assert len(assistant_tools.TOOLS) >= 130
    for name, spec in assistant_tools.TOOLS.items():
        assert spec["inputSchema"] == spec["model"].model_json_schema(), name
        assert spec["description"] == inspect.getdoc(spec["fn"]), name
        assert spec["capability"] in CAPABILITIES, name
        assert all(type(spec[key]) is bool for key in ("private", "writes", "external", "native")), name


def test_call_specific_schema_changes_cannot_mutate_shared_contract(monkeypatch):
    from copy import deepcopy

    before = deepcopy(assistant_tools.TOOL_CONTRACTS)
    monkeypatch.setattr(assistant_tools, "permitted", lambda *args: None)
    result = assistant_tools.catalogue({"actor_id": "test", "data_owner": "test"})
    result[0]["inputSchema"]["test_mutation"] = True
    assert assistant_tools.TOOL_CONTRACTS == before
